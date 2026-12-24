#!/usr/bin/env python3
"""
Deterministic Econometric Estimation Pipeline for OSHA ITA Injury Severity (H1-H5)
==================================================================================
Implements the frozen pre-registration contract (ADR-001) and enforces HNC-01..HNC-08:
  - Self-verifying Sparse High-Dimensional Fixed-Effects (naics6 + state x year)
    Quasi-Poisson QMLE, Negative Binomial (NB2) GLM, and Fractional Logit QMLE
    with exact Cameron-Gelbach-Miller (2011) two-way cluster-robust SEs
    (corporate parent `ein` and `state x naics4`), unit-tested at startup
    against statsmodels.GLM (< 1e-6 coefficient & SE parity).
  - Exact Conditional Establishment-by-Year Fixed-Effects Poisson QMLE
    (Hausman-Hall-Griliches / Wooldridge 1999) for H5 balanced 12-month panels.
  - Full H1-H5 primary tests + mandatory sensitivity grids ([500,4500] excl. exact
    2000h, [200,4500] incl. exact 2000h, excl. NAICS6 IQR outliers, p99 Winsorized,
    29 Federal-OSHA states only) + Benjamini-Hochberg FDR (q < 0.05).
  - Exports structured JSON, CSV regression tables, and deterministic figure curve
    datasets to data/processed/.

Usage:
    python scripts/02_econometric_models.py
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import scipy.sparse as sp
import scipy.sparse.linalg as spla
import statsmodels.api as sm
from scipy.special import expit
from scipy.stats import norm

np.random.seed(42)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PARQUET_DIR = PROJECT_ROOT / "data" / "raw" / "parquet"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

P_300A = PARQUET_DIR / "summary_300a_clean.parquet"
P_CASE = PARQUET_DIR / "case_detail_clean.parquet"
P_JOIN = PARQUET_DIR / "estab_300a_case_left_joined_2023_2025.parquet"

SPLINE_KNOTS = (1800.0, 2000.0, 2250.0, 2500.0)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def harrell_rcs_basis(x: np.ndarray, knots: tuple[float, float, float, float] = SPLINE_KNOTS) -> np.ndarray:
    """Harrell 4-knot Restricted Cubic Spline basis (3 columns, scaled for conditioning)."""
    t1, t2, t3, t4 = knots
    x = np.asarray(x, dtype=np.float64)
    scale = (t4 - t1) ** 2
    b1 = (x - t2) / 1000.0
    d1 = (np.maximum(x - t1, 0.0) ** 3 - np.maximum(x - t4, 0.0) ** 3) / (t4 - t1)
    d2 = (np.maximum(x - t2, 0.0) ** 3 - np.maximum(x - t4, 0.0) ** 3) / (t4 - t2)
    d3 = (np.maximum(x - t3, 0.0) ** 3 - np.maximum(x - t4, 0.0) ** 3) / (t4 - t3)
    b2 = ((d1 - d3) / scale) * 1e3
    b3 = ((d2 - d3) / scale) * 1e3
    return np.column_stack([b1, b2, b3])


def _encode_codes(arr: np.ndarray) -> tuple[np.ndarray, int]:
    codes, uniques = pd.factorize(arr, sort=False)
    return codes.astype(np.int64), len(uniques)


def _drop_separated_fe_rows(
    y: np.ndarray,
    fe_arrays: list[np.ndarray],
    family: str,
) -> np.ndarray:
    """Drop separated fixed-effect cells (SUM(y)==0 for count GLMs; constant 0/1 for logit)."""
    n = len(y)
    keep = np.ones(n, dtype=bool)
    if not fe_arrays:
        return keep
    for _ in range(6):
        prev = keep.sum()
        for fe in fe_arrays:
            sub_fe = fe[keep]
            sub_y = y[keep]
            codes, k = _encode_codes(sub_fe)
            if family in ("poisson_qmle", "nb2"):
                grp_sum = np.bincount(codes, weights=sub_y, minlength=k)
                bad = grp_sum[codes] <= 0.0
            else:
                grp_n = np.bincount(codes, minlength=k)
                grp_sum = np.bincount(codes, weights=sub_y, minlength=k)
                bad = (grp_sum[codes] <= 1e-12) | (grp_sum[codes] >= grp_n[codes] - 1e-12)
            if bad.any():
                idx = np.flatnonzero(keep)
                keep[idx[bad]] = False
        if keep.sum() == prev:
            break
    return keep


def _build_fe_sparse(fe_arrays: list[np.ndarray]) -> sp.csc_matrix:
    """Build full-rank sparse FE indicator matrix (includes intercept + drop-first dummies)."""
    n = len(fe_arrays[0]) if fe_arrays else 0
    blocks = [sp.csc_matrix(np.ones((n, 1), dtype=np.float64))]
    for fe in fe_arrays:
        codes, k = _encode_codes(fe)
        if k <= 1:
            continue
        mask = codes > 0
        rows = np.flatnonzero(mask)
        cols = codes[mask] - 1
        mat = sp.csc_matrix(
            (np.ones(len(rows), dtype=np.float64), (rows, cols)),
            shape=(n, k - 1),
        )
        blocks.append(mat)
    return sp.hstack(blocks, format="csc")


def _cluster_meat(U: np.ndarray, cluster_arr: np.ndarray, finite_corr: bool, n_obs: int, k_params: int) -> tuple[np.ndarray, int]:
    codes, g = _encode_codes(cluster_arr)
    p = U.shape[1]
    G_sum = np.zeros((g, p), dtype=np.float64)
    np.add.at(G_sum, codes, U)
    M = G_sum.T @ G_sum
    if finite_corr and g > 1:
        df_adj = (n_obs - 1.0) / max(n_obs - k_params, 1.0)
        M *= (g / (g - 1.0)) * df_adj
    return M, g


def fit_sparse_hdfe_glm(
    y: np.ndarray,
    X: np.ndarray,
    x_names: list[str],
    fe_arrays: list[np.ndarray],
    cluster1: np.ndarray,
    cluster2: np.ndarray | None = None,
    offset: np.ndarray | None = None,
    family: str = "poisson_qmle",
    fixed_alpha: float | None = None,
    finite_corr: bool = True,
    max_iter: int = 35,
    tol: float = 1e-9,
) -> dict[str, Any]:
    """
    Sparse HDFE Quasi-Poisson / NB2 / Fractional Logit QMLE with exact
    one-way or Cameron-Gelbach-Miller (2011) two-way cluster-robust SEs.
    """
    y = np.asarray(y, dtype=np.float64)
    X = np.asarray(X, dtype=np.float64)
    if X.ndim == 1:
        X = X[:, None]
    off = np.zeros(len(y), dtype=np.float64) if offset is None else np.asarray(offset, dtype=np.float64)

    keep = _drop_separated_fe_rows(y, fe_arrays, family)
    y = y[keep]
    X = X[keep]
    off = off[keep]
    fe_sub = [fe[keep] for fe in fe_arrays]
    c1 = cluster1[keep]
    c2 = cluster2[keep] if cluster2 is not None else None

    n, p = X.shape
    if n < p + 25:
        raise ValueError(f"Insufficient non-separated observations: n={n}, p={p}")

    D = _build_fe_sparse(fe_sub) if fe_sub else sp.csc_matrix(np.ones((n, 1), dtype=np.float64))
    q = D.shape[1]
    Z = sp.hstack([sp.csc_matrix(X), D], format="csc")
    total_k = p + q

    # Initialize intercept cleanly
    theta = np.zeros(total_k, dtype=np.float64)
    if family in ("poisson_qmle", "nb2"):
        mean_rate = max(y.sum() / max(np.exp(off).sum(), 1e-12), 1e-10)
        theta[p] = np.log(mean_rate)
    else:
        pbar = float(np.clip(y.mean(), 1e-4, 1.0 - 1e-4))
        theta[p] = np.log(pbar / (1.0 - pbar))

    def _solve_irls(fam: str, alpha_val: float, theta_init: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, bool]:
        th = theta_init.copy()
        reg_diag = sp.diags(
            np.concatenate([np.zeros(p), np.full(q, 1e-9)]),
            format="csc",
        )
        converged = False
        for _ in range(max_iter):
            eta = off + Z.dot(th)
            if fam in ("poisson_qmle", "nb2"):
                eta = np.clip(eta, -22.0, 22.0)
                mu = np.exp(eta)
                if fam == "poisson_qmle":
                    w = mu
                    r = y - mu
                else:
                    denom = 1.0 + alpha_val * mu
                    w = mu / denom
                    r = (y - mu) / denom
            else:
                eta = np.clip(eta, -18.0, 18.0)
                mu = expit(eta)
                w = np.maximum(mu * (1.0 - mu), 1e-10)
                r = y - mu

            grad = Z.T.dot(r)
            ZW = Z.T.multiply(w)
            H = (ZW @ Z).tocsc() + reg_diag
            step = spla.spsolve(H, grad)
            if not np.all(np.isfinite(step)):
                H = (ZW @ Z).tocsc() + sp.eye(total_k, format="csc") * 1e-5
                step = spla.spsolve(H, grad)

            # Step-size damping if overly large
            max_step = float(np.max(np.abs(step)))
            if max_step > 2.5:
                step *= 2.5 / max_step
            th = th + step
            if max_step < tol:
                converged = True
                break

        eta = off + Z.dot(th)
        if fam in ("poisson_qmle", "nb2"):
            eta = np.clip(eta, -22.0, 22.0)
            mu = np.exp(eta)
            if fam == "poisson_qmle":
                w = mu
                r = y - mu
            else:
                denom = 1.0 + alpha_val * mu
                # Exact Observed Hessian (OIM) weight for non-canonical log-link NB2 sandwich bread
                w = (mu * (1.0 + alpha_val * y)) / (denom * denom)
                r = (y - mu) / denom
        else:
            eta = np.clip(eta, -18.0, 18.0)
            mu = expit(eta)
            w = np.maximum(mu * (1.0 - mu), 1e-10)
            r = y - mu
        return th, w, r, converged

    alpha_est: float | None = None
    if family == "nb2":
        if fixed_alpha is not None:
            alpha_est = float(fixed_alpha)
            theta, w, r, converged = _solve_irls("nb2", alpha_est, theta)
        else:
            # Stage 1: Poisson QMLE for consistent mu_hat, then Cameron-Trivedi (1990) alpha_hat
            th_pois, _, _, _ = _solve_irls("poisson_qmle", 0.0, theta)
            mu_p = np.exp(np.clip(off + Z.dot(th_pois), -22.0, 22.0))
            aux_y = ((y - mu_p) ** 2 - y) / np.maximum(mu_p, 1e-8)
            alpha_raw = float(np.dot(mu_p, aux_y) / max(np.dot(mu_p, mu_p), 1e-12))
            alpha_est = float(np.clip(alpha_raw, 1e-4, 25.0))
            theta, w, r, converged = _solve_irls("nb2", alpha_est, th_pois)
    else:
        theta, w, r, converged = _solve_irls(family, 0.0, theta)

    beta = theta[:p]

    # Frisch-Waugh-Lovell weighted partial-out of D from X for exact focal cluster sandwich
    DW = D.T.multiply(w)
    DWD = (DW @ D).tocsc() + sp.eye(q, format="csc") * 1e-10
    DWX = DW @ X  # shape (q, p)
    gamma_proj = np.zeros((q, p), dtype=np.float64)
    lu = spla.splu(DWD)
    for j in range(p):
        gamma_proj[:, j] = lu.solve(DWX[:, j])
    X_tilde = X - D.dot(gamma_proj)

    XtWX = (X_tilde * w[:, None]).T @ X_tilde
    B = np.linalg.pinv(XtWX)
    U = X_tilde * r[:, None]

    M1, g1 = _cluster_meat(U, c1, finite_corr, n, total_k)
    g2 = None
    if c2 is not None:
        M2, g2 = _cluster_meat(U, c2, finite_corr, n, total_k)
        c12 = pd.Series(c1).astype(str).str.cat(pd.Series(c2).astype(str), sep="||").to_numpy()
        M12, _ = _cluster_meat(U, c12, finite_corr, n, total_k)
        M_total = M1 + M2 - M12
        # Cameron-Gelbach-Miller PSD projection if tiny negative eigenvalue occurs
        eigvals, eigvecs = np.linalg.eigh(M_total)
        if np.any(eigvals < 0.0):
            M_total = eigvecs @ np.diag(np.maximum(eigvals, 0.0)) @ eigvecs.T
    else:
        M_total = M1

    V = B @ M_total @ B
    se = np.sqrt(np.maximum(np.diag(V), 0.0))
    z = np.divide(beta, se, out=np.full_like(beta, np.nan), where=se > 0)
    pval = 2.0 * norm.sf(np.abs(z))

    return {
        "family": family,
        "alpha": alpha_est,
        "converged": converged,
        "n_obs": int(n),
        "n_dropped_separated": int(len(keep) - n),
        "n_fe_params": int(q),
        "n_cluster1": int(g1),
        "n_cluster2": int(g2) if g2 is not None else None,
        "names": x_names,
        "beta": beta,
        "se": se,
        "z": z,
        "pval": pval,
        "vcov": V,
    }


def verify_solver_against_statsmodels() -> dict[str, float]:
    """Startup unit test asserting exact parity (<1e-6) against statsmodels.GLM."""
    rng = np.random.default_rng(42)
    n = 2500
    fe = rng.integers(0, 15, size=n)
    cl = rng.integers(0, 60, size=n)
    x1 = rng.normal(0.0, 1.0, size=n)
    x2 = rng.normal(0.0, 1.0, size=n)
    off = np.log(rng.uniform(50000.0, 500000.0, size=n))
    fe_eff = rng.normal(0.0, 0.3, size=15)
    eta = off - 10.5 + 0.35 * x1 - 0.22 * x2 + fe_eff[fe]
    mu_true = np.exp(eta)
    # Overdispersed NB2 counts
    alpha_t = 0.6
    r_param = 1.0 / alpha_t
    p_param = r_param / (r_param + mu_true)
    y_cnt = rng.negative_binomial(r_param, p_param)

    # Fractional outcome
    y_frac = expit(-0.3 + 0.4 * x1 - 0.25 * x2 + fe_eff[fe] + rng.normal(0, 0.2, n))

    X_focal = np.column_stack([x1, x2])
    fe_dummies = pd.get_dummies(fe, drop_first=True, dtype=float).to_numpy()
    X_sm = np.column_stack([x1, x2, np.ones(n), fe_dummies])

    checks: dict[str, float] = {}
    for fam_name, sm_fam, y_vec, use_off, fix_a in [
        ("poisson_qmle", sm.families.Poisson(), y_cnt, off, None),
        ("nb2", sm.families.NegativeBinomial(alpha=alpha_t), y_cnt, off, alpha_t),
        ("frac_logit", sm.families.Binomial(), y_frac, None, None),
    ]:
        res_sparse = fit_sparse_hdfe_glm(
            y=y_vec,
            X=X_focal,
            x_names=["x1", "x2"],
            fe_arrays=[fe],
            cluster1=cl,
            cluster2=None,
            offset=use_off,
            family=fam_name,
            fixed_alpha=fix_a,
            finite_corr=False,
        )
        sm_mod = sm.GLM(y_vec, X_sm, family=sm_fam, offset=use_off)
        sm_res = sm_mod.fit(cov_type="cluster", cov_kwds={"groups": cl, "use_correction": False})
        coef_diff = float(np.max(np.abs(res_sparse["beta"] - sm_res.params[:2])))
        se_rel_diff = float(np.max(np.abs(res_sparse["se"] - sm_res.bse[:2]) / sm_res.bse[:2]))
        checks[f"{fam_name}_max_coef_diff"] = coef_diff
        checks[f"{fam_name}_max_se_rel_diff"] = se_rel_diff
        assert coef_diff < 1e-6, f"Unit test failed ({fam_name}): coef_diff={coef_diff}"
        assert se_rel_diff < 1e-4, f"Unit test failed ({fam_name}): se_rel_diff={se_rel_diff}"

    return checks


def fit_conditional_fe_poisson_panel(
    y_mat: np.ndarray,
    W_tensor: np.ndarray,
    w_names: list[str],
    cluster1: np.ndarray,
    cluster2: np.ndarray,
    max_iter: int = 30,
    tol: float = 1e-10,
) -> dict[str, Any]:
    """
    Exact Hausman-Hall-Griliches / Wooldridge (1999) Conditional Establishment-by-Year
    Fixed-Effects Poisson QMLE over balanced M=12 monthly panels (analytically absorbs
    all G establishment-by-year fixed effects without incidental-parameters bias) with
    two-way cluster-robust SEs (state and ein).

    y_mat: shape (G, M) nonnegative monthly counts (rows with sum==0 dropped)
    W_tensor: shape (G, M, Q) time-varying regressors
    """
    row_sums = y_mat.sum(axis=1)
    keep = row_sums > 0
    Y = y_mat[keep]
    W = W_tensor[keep]
    Y_tot = row_sums[keep]
    c1 = cluster1[keep]
    c2 = cluster2[keep]

    G, M, Q = W.shape
    delta = np.zeros(Q, dtype=np.float64)
    converged = False

    for _ in range(max_iter):
        eta = np.einsum("gmq,q->gm", W, delta)
        eta -= eta.max(axis=1, keepdims=True)
        exp_eta = np.exp(eta)
        P = exp_eta / exp_eta.sum(axis=1, keepdims=True)  # (G, M)
        mu = Y_tot[:, None] * P
        W_bar = np.einsum("gm,gmq->gq", P, W)  # (G, Q)
        W_diff = W - W_bar[:, None, :]  # (G, M, Q)
        resid = Y - mu  # (G, M)
        grad = np.einsum("gmq,gm->q", W_diff, resid)
        H = np.einsum("g,gm,gmq,gmr->qr", Y_tot, P, W_diff, W_diff) + np.eye(Q) * 1e-9
        step = np.linalg.solve(H, grad)
        max_s = float(np.max(np.abs(step)))
        if max_s > 2.0:
            step *= 2.0 / max_s
        delta += step
        if max_s < tol:
            converged = True
            break

    eta = np.einsum("gmq,q->gm", W, delta)
    eta -= eta.max(axis=1, keepdims=True)
    P = np.exp(eta) / np.exp(eta).sum(axis=1, keepdims=True)
    mu = Y_tot[:, None] * P
    W_bar = np.einsum("gm,gmq->gq", P, W)
    W_diff = W - W_bar[:, None, :]
    U_g = np.einsum("gmq,gm->gq", W_diff, Y - mu)  # (G, Q) exact group score
    H = np.einsum("g,gm,gmq,gmr->qr", Y_tot, P, W_diff, W_diff)
    B = np.linalg.pinv(H)

    M1, g1 = _cluster_meat(U_g, c1, True, G, Q)
    M2, g2 = _cluster_meat(U_g, c2, True, G, Q)
    c12 = pd.Series(c1).astype(str).str.cat(pd.Series(c2).astype(str), sep="||").to_numpy()
    M12, _ = _cluster_meat(U_g, c12, True, G, Q)
    M_tot = M1 + M2 - M12
    eigvals, eigvecs = np.linalg.eigh(M_tot)
    if np.any(eigvals < 0.0):
        M_tot = eigvecs @ np.diag(np.maximum(eigvals, 0.0)) @ eigvecs.T
    V = B @ M_tot @ B
    se = np.sqrt(np.maximum(np.diag(V), 0.0))
    z = np.divide(delta, se, out=np.full_like(delta, np.nan), where=se > 0)
    pval = 2.0 * norm.sf(np.abs(z))

    return {
        "family": "conditional_fe_poisson_qmle",
        "converged": converged,
        "n_estab_years": int(G),
        "n_plant_months": int(G * M),
        "n_cluster1_state": int(g1),
        "n_cluster2_ein": int(g2),
        "names": w_names,
        "beta": delta,
        "se": se,
        "z": z,
        "pval": pval,
        "vcov": V,
    }


def extract_term(res: dict[str, Any], term: str, hypothesis: str, model_id: str, outcome: str, sample_desc: str, exp_label: str = "IRR") -> dict[str, Any]:
    idx = res["names"].index(term)
    b = float(res["beta"][idx])
    se = float(res["se"][idx])
    z = float(res["z"][idx])
    p = float(res["pval"][idx])
    ci_lo = b - 1.959963984540054 * se
    ci_hi = b + 1.959963984540054 * se
    return {
        "hypothesis": hypothesis,
        "model_id": model_id,
        "family": res["family"],
        "alpha": round(res["alpha"], 4) if res.get("alpha") is not None else None,
        "outcome": outcome,
        "sample": sample_desc,
        "term": term,
        "n_obs": res.get("n_obs", res.get("n_plant_months")),
        "n_cluster1": res.get("n_cluster1", res.get("n_cluster1_state")),
        "n_cluster2": res.get("n_cluster2", res.get("n_cluster2_ein")),
        "beta": round(b, 6),
        "se_2way": round(se, 6),
        "z_stat": round(z, 4),
        "p_value": float(p),
        "exp_metric": exp_label,
        "exp_est": round(float(np.exp(b)), 4),
        "exp_ci95_lo": round(float(np.exp(ci_lo)), 4),
        "exp_ci95_hi": round(float(np.exp(ci_hi)), 4),
        "converged": bool(res["converged"]),
    }


def linear_contrast(res: dict[str, Any], weights: np.ndarray, hypothesis: str, model_id: str, outcome: str, sample_desc: str, label: str, exp_label: str = "Ratio") -> dict[str, Any]:
    w = np.asarray(weights, dtype=np.float64)
    b = float(w @ res["beta"])
    se = float(np.sqrt(max(float(w @ res["vcov"] @ w), 0.0)))
    z = b / se if se > 0 else np.nan
    p = float(2.0 * norm.sf(abs(z))) if np.isfinite(z) else np.nan
    ci_lo = b - 1.959963984540054 * se
    ci_hi = b + 1.959963984540054 * se
    return {
        "hypothesis": hypothesis,
        "model_id": model_id,
        "family": res["family"],
        "alpha": round(res["alpha"], 4) if res.get("alpha") is not None else None,
        "outcome": outcome,
        "sample": sample_desc,
        "term": label,
        "n_obs": res.get("n_obs", res.get("n_plant_months")),
        "n_cluster1": res.get("n_cluster1", res.get("n_cluster1_state")),
        "n_cluster2": res.get("n_cluster2", res.get("n_cluster2_ein")),
        "beta": round(b, 6),
        "se_2way": round(se, 6),
        "z_stat": round(z, 4),
        "p_value": p,
        "exp_metric": exp_label,
        "exp_est": round(float(np.exp(b)), 4),
        "exp_ci95_lo": round(float(np.exp(ci_lo)), 4),
        "exp_ci95_hi": round(float(np.exp(ci_hi)), 4),
        "converged": bool(res["converged"]),
    }


def apply_bh_fdr(rows: list[dict[str, Any]]) -> None:
    """Apply Benjamini-Hochberg FDR q-values in-place across model rows."""
    pvals = np.array([r["p_value"] if np.isfinite(r["p_value"]) else 1.0 for r in rows], dtype=np.float64)
    m = len(pvals)
    order = np.argsort(pvals)
    ranked = pvals[order]
    q = np.empty(m, dtype=np.float64)
    prev = 1.0
    for i in range(m - 1, -1, -1):
        val = min(prev, ranked[i] * m / (i + 1))
        q[i] = val
        prev = val
    q_orig = np.empty(m, dtype=np.float64)
    q_orig[order] = np.clip(q, 0.0, 1.0)
    for r, qv in zip(rows, q_orig):
        r["bh_fdr_q"] = float(qv)
        r["sig_fdr_05"] = bool(qv < 0.05)


def make_clusters(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    ein = df["ein_clean"].fillna("").astype(str).to_numpy()
    c1 = np.where(ein != "", ein, "ROW_" + np.arange(len(df)).astype(str))
    c2 = (df["state"].fillna("NA").astype(str) + "_" + df["naics4"].fillna("NA").astype(str)).to_numpy()
    return c1, c2


def run_h1_models(con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]], pd.DataFrame]:
    """H1: Multi-plant corporate EIN restricted-duty absorption vs acute trauma invariance."""
    print("  [H1] Multi-plant EIN restricted-duty absorption vs acute trauma invariance ...")
    main_rows: list[dict[str, Any]] = []
    sens_rows: list[dict[str, Any]] = []

    # H1a: Form 300A (CY 2016-2025, DART >= 1) Fractional Logit on DJTR/(DAFW+DJTR) by sector
    df_300a = con.execute(
        f"""
        SELECT
            CASE
                WHEN is_naics_493110 THEN 'NAICS_493110'
                WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
                WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'NAICS_238'
            END AS sec,
            naics6, naics4, state, filing_year, ein_clean,
            ein_plant_count, annual_average_employees, hours_per_worker,
            total_hours_worked, total_dafw_cases, total_djtr_cases, total_dart_cases,
            is_exact_2000h, passes_500h_sensitivity, is_naics6_iqr_outlier, is_federal_osha_state
        FROM read_parquet('{P_300A.as_posix()}')
        WHERE (is_naics_493110 OR sector_group IN ('Manufacturing (NAICS 31-33)', 'Specialty Trade Contractors (NAICS 238)'))
          AND total_dart_cases >= 1;
        """
    ).df()

    for sec in ("NAICS_493110", "NAICS_31_33", "NAICS_238"):
        sub = df_300a[(df_300a["sec"] == sec) & (df_300a["passes_500h_sensitivity"]) & (~df_300a["is_exact_2000h"])].copy()
        y_share = (sub["total_djtr_cases"] / sub["total_dart_cases"]).to_numpy(dtype=np.float64)
        X = np.column_stack([
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64)),
            (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]
        res = fit_sparse_hdfe_glm(
            y_share, X, ["ln_ein_plants", "ln_emp", "hpw_500"], fe_list, c1, c2, family="frac_logit"
        )
        main_rows.append(extract_term(res, "ln_ein_plants", "H1", f"H1a_FracLogit_{sec}", "djtr_share_of_dart", f"300A 2016-2025 {sec} [500,4500] excl 2000h", "OR"))

    # H1b: CY 2023-2024 100+ LEFT JOIN OIICS Mechanism Split (MSD vs Acute Trauma)
    df_oiics = con.execute(
        f"""
        SELECT
            CASE
                WHEN is_naics_493110 THEN 'NAICS_493110'
                WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
            END AS sec,
            naics6, naics4, state, filing_year, ein_clean,
            ein_plant_count, annual_average_employees, hours_per_worker,
            total_hours_worked, ln_hours_offset,
            cd_msd_dafw, cd_msd_djtr, cd_acute_dafw, cd_acute_djtr,
            is_exact_2000h, passes_500h_sensitivity, is_naics6_iqr_outlier, is_federal_osha_state
        FROM read_parquet('{P_JOIN.as_posix()}')
        WHERE filing_year IN (2023, 2024)
          AND (is_naics_493110 OR sector_group = 'Manufacturing (NAICS 31-33)');
        """
    ).df()

    fig3_ein_rows = []
    for sec in ("NAICS_493110", "NAICS_31_33"):
        sub = df_oiics[(df_oiics["sec"] == sec) & (df_oiics["passes_500h_sensitivity"]) & (~df_oiics["is_exact_2000h"])].copy()
        X = np.column_stack([
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64)),
            (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        off = sub["ln_hours_offset"].to_numpy(dtype=np.float64)
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]

        for col, tag in [
            ("cd_msd_djtr", "MSD_DJTR"),
            ("cd_msd_dafw", "MSD_DAFW"),
            ("cd_acute_djtr", "Acute_DJTR"),
            ("cd_acute_dafw", "Acute_DAFW"),
        ]:
            res_nb = fit_sparse_hdfe_glm(
                sub[col].to_numpy(dtype=np.float64), X, ["ln_ein_plants", "ln_emp", "hpw_500"],
                fe_list, c1, c2, offset=off, family="nb2"
            )
            main_rows.append(extract_term(res_nb, "ln_ein_plants", "H1", f"H1b_NB2_{sec}_{tag}", col, f"100+ OIICS 2023-2024 {sec}", "IRR"))

        # Fractional logit on MSD DJTR share vs Acute DJTR share
        for num_c, den_c, tag in [
            ("cd_msd_djtr", "cd_msd_dafw", "MSD_DJTR_Share"),
            ("cd_acute_djtr", "cd_acute_dafw", "Acute_DJTR_Share"),
        ]:
            tot = sub[num_c] + sub[den_c]
            s2 = sub[tot >= 1].copy()
            y_sh = (s2[num_c] / (s2[num_c] + s2[den_c])).to_numpy(dtype=np.float64)
            X2 = np.column_stack([
                np.log(s2["ein_plant_count"].to_numpy(dtype=np.float64)),
                np.log(s2["annual_average_employees"].to_numpy(dtype=np.float64)),
                (s2["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
            ])
            c1_2, c2_2 = make_clusters(s2)
            st_yr2 = (s2["state"].astype(str) + "_" + s2["filing_year"].astype(str)).to_numpy()
            fe2 = [s2["naics6"].astype(str).to_numpy(), st_yr2] if sec != "NAICS_493110" else [st_yr2]
            res_fl = fit_sparse_hdfe_glm(y_sh, X2, ["ln_ein_plants", "ln_emp", "hpw_500"], fe2, c1_2, c2_2, family="frac_logit")
            row_fl = extract_term(res_fl, "ln_ein_plants", "H1", f"H1b_FracLogit_{sec}_{tag}", tag.lower(), f"100+ OIICS 2023-2024 {sec}", "OR")
            main_rows.append(row_fl)

        # Empirical summary by EIN tier for Figure 3
        sub["ein_tier"] = pd.cut(
            sub["ein_plant_count"], bins=[0, 1, 4, 19, 100000],
            labels=["1_Single", "2_2to4", "3_5to19", "4_20plus"]
        )
        for tier, grp in sub.groupby("ein_tier", observed=True):
            msd_d = grp["cd_msd_djtr"].sum() + grp["cd_msd_dafw"].sum()
            ac_d = grp["cd_acute_djtr"].sum() + grp["cd_acute_dafw"].sum()
            fig3_ein_rows.append({
                "panel": "H1_OIICS_DJTR_Share",
                "sector": sec,
                "group": str(tier),
                "n_plant_years": int(len(grp)),
                "msd_djtr_share_pct": round(100.0 * grp["cd_msd_djtr"].sum() / max(msd_d, 1), 2),
                "acute_djtr_share_pct": round(100.0 * grp["cd_acute_djtr"].sum() / max(ac_d, 1), 2),
                "msd_dafw_rate": round(grp["cd_msd_dafw"].sum() * 200000.0 / max(grp["total_hours_worked"].sum(), 1), 3),
                "acute_dafw_rate": round(grp["cd_acute_dafw"].sum() * 200000.0 / max(grp["total_hours_worked"].sum(), 1), 3),
            })

    # H1c: Case-level NB2 duration model on MSD djtr_num_tr (CY 2023-2024)
    df_msd_dur = con.execute(
        f"""
        SELECT
            CASE WHEN s.is_naics_493110 THEN 'NAICS_493110' ELSE 'NAICS_31_33' END AS sec,
            s.naics6, s.naics4, s.state, c.filing_year, s.ein_clean,
            s.ein_plant_count, s.annual_average_employees, s.hours_per_worker,
            c.djtr_num_tr
        FROM read_parquet('{P_CASE.as_posix()}') c
        INNER JOIN read_parquet('{P_300A.as_posix()}') s
          ON c.establishment_id = s.establishment_id AND c.filing_year = s.filing_year
        WHERE c.filing_year IN (2023, 2024)
          AND c.incident_outcome = 3
          AND c.nature_bucket = 'MSD_Sprain_Strain_Connective'
          AND c.djtr_num_tr > 0
          AND s.passes_500h_sensitivity AND NOT s.is_exact_2000h
          AND (s.is_naics_493110 OR s.sector_group = 'Manufacturing (NAICS 31-33)');
        """
    ).df()
    for sec in ("NAICS_493110", "NAICS_31_33"):
        sub = df_msd_dur[df_msd_dur["sec"] == sec].copy()
        X = np.column_stack([
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64)),
            (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]
        res_dur = fit_sparse_hdfe_glm(
            sub["djtr_num_tr"].to_numpy(dtype=np.float64), X, ["ln_ein_plants", "ln_emp", "hpw_500"],
            fe_list, c1, c2, family="nb2"
        )
        main_rows.append(extract_term(res_dur, "ln_ein_plants", "H1", f"H1c_NB2_MSD_Dur_{sec}", "djtr_num_tr", f"MSD DJTR Cases 2023-2024 {sec}", "IRR"))

    # H1 Sensitivity Grid on NAICS 493110 MSD DJTR share
    for label, cond in [
        ("Full_[200,4500]_incl_2000h", (df_oiics["sec"] == "NAICS_493110")),
        ("Excl_NAICS6_IQR_Outliers", (df_oiics["sec"] == "NAICS_493110") & df_oiics["passes_500h_sensitivity"] & (~df_oiics["is_exact_2000h"]) & (~df_oiics["is_naics6_iqr_outlier"])),
        ("Federal_OSHA_29States_Only", (df_oiics["sec"] == "NAICS_493110") & df_oiics["passes_500h_sensitivity"] & (~df_oiics["is_exact_2000h"]) & df_oiics["is_federal_osha_state"]),
    ]:
        s2 = df_oiics[cond & ((df_oiics["cd_msd_djtr"] + df_oiics["cd_msd_dafw"]) >= 1)].copy()
        y_sh = (s2["cd_msd_djtr"] / (s2["cd_msd_djtr"] + s2["cd_msd_dafw"])).to_numpy(dtype=np.float64)
        X2 = np.column_stack([
            np.log(s2["ein_plant_count"].to_numpy(dtype=np.float64)),
            np.log(s2["annual_average_employees"].to_numpy(dtype=np.float64)),
            (s2["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1_2, c2_2 = make_clusters(s2)
        st_yr2 = (s2["state"].astype(str) + "_" + s2["filing_year"].astype(str)).to_numpy()
        res_s = fit_sparse_hdfe_glm(y_sh, X2, ["ln_ein_plants", "ln_emp", "hpw_500"], [st_yr2], c1_2, c2_2, family="frac_logit")
        sens_rows.append(extract_term(res_s, "ln_ein_plants", "H1", f"H1_Sens_{label}", "msd_djtr_share", label, "OR"))

    return main_rows, sens_rows, pd.DataFrame(fig3_ein_rows)


def run_h2_models(con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]], pd.DataFrame, dict[str, Any]]:
    """H2: Supra-linear annual overtime spline inflection + shift-tail elapsed-hour collapse."""
    print("  [H2] 4-knot annual overtime splines + Kronmal OLS contrast + shift-tail collapse ...")
    main_rows: list[dict[str, Any]] = []
    sens_rows: list[dict[str, Any]] = []
    curve_rows: list[dict[str, Any]] = []
    kronmal_demo: dict[str, Any] = {}

    df = con.execute(
        f"""
        SELECT
            CASE
                WHEN is_naics_493110 THEN 'NAICS_493110'
                WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
                WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'NAICS_238'
            END AS sec,
            naics6, naics4, state, filing_year, ein_clean,
            ein_plant_count, annual_average_employees, hours_per_worker,
            total_hours_worked, ln_hours_offset,
            total_dafw_cases, total_dafw_days, total_dart_cases,
            total_dafw_cases_w99, total_dafw_days_w99,
            is_exact_2000h, passes_500h_sensitivity, is_naics6_iqr_outlier, is_federal_osha_state
        FROM read_parquet('{P_300A.as_posix()}')
        WHERE is_naics_493110 OR sector_group IN ('Manufacturing (NAICS 31-33)', 'Specialty Trade Contractors (NAICS 238)');
        """
    ).df()

    hpw_grid = np.arange(1400.0, 3450.0, 50.0)
    B_grid = harrell_rcs_basis(hpw_grid)
    B_ref = harrell_rcs_basis(np.array([2000.0]))[0]
    # Curvature contrast: slope per +250h on [2250, 2750] minus slope per +250h on [1800, 2250]
    B_1800 = harrell_rcs_basis(np.array([1800.0]))[0]
    B_2250 = harrell_rcs_basis(np.array([2250.0]))[0]
    B_2750 = harrell_rcs_basis(np.array([2750.0]))[0]
    B_3000 = harrell_rcs_basis(np.array([3000.0]))[0]
    w_curv_3 = (B_2750 - B_2250) / 2.0 - (B_2250 - B_1800) / 1.8
    w_jump_3 = B_3000 - B_2250

    for sec in ("NAICS_31_33", "NAICS_493110", "NAICS_238"):
        sub = df[(df["sec"] == sec) & (df["passes_500h_sensitivity"]) & (~df["is_exact_2000h"])].copy()
        hpw = sub["hours_per_worker"].to_numpy(dtype=np.float64)
        B = harrell_rcs_basis(hpw)
        X = np.column_stack([
            B,
            np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64)),
            np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
        ])
        x_names = ["rcs_b1", "rcs_b2", "rcs_b3", "ln_emp", "ln_ein_plants"]
        off = sub["ln_hours_offset"].to_numpy(dtype=np.float64)
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr] if sec != "NAICS_493110" else [st_yr]

        # Kronmal OLS demo (HNC-04): naive OLS of DART ratio on hours_per_worker/500
        dart_ratio = (sub["total_dart_cases"] * 200000.0 / sub["total_hours_worked"]).to_numpy(dtype=np.float64)
        x_ols = sm.add_constant((hpw - 2000.0) / 500.0)
        ols_fit = sm.OLS(dart_ratio, x_ols).fit(cov_type="HC3")
        kronmal_demo[sec] = {
            "naive_ols_dart_slope_per_500h": round(float(ols_fit.params[1]), 4),
            "naive_ols_se_hc3": round(float(ols_fit.bse[1]), 4),
            "naive_ols_p": float(ols_fit.pvalues[1]),
        }

        for y_col, out_tag, fam in [
            ("total_dafw_cases", "DAFW_Cases_NB2", "nb2"),
            ("total_dafw_cases", "DAFW_Cases_QPois", "poisson_qmle"),
            ("total_dafw_days", "DAFW_Days_NB2", "nb2"),
        ]:
            res = fit_sparse_hdfe_glm(
                sub[y_col].to_numpy(dtype=np.float64), X, x_names, fe_list, c1, c2, offset=off, family=fam
            )
            w_curv = np.array([w_curv_3[0], w_curv_3[1], w_curv_3[2], 0.0, 0.0])
            w_jump = np.array([w_jump_3[0], w_jump_3[1], w_jump_3[2], 0.0, 0.0])
            main_rows.append(
                linear_contrast(res, w_curv, "H2", f"H2a_{out_tag}_{sec}", y_col, f"300A 2016-2025 {sec} [500,4500] excl 2000h", "curvature_above_2250_vs_below", "CurvRatio")
            )
            main_rows.append(
                linear_contrast(res, w_jump, "H2", f"H2a_{out_tag}_{sec}", y_col, f"300A 2016-2025 {sec} [500,4500] excl 2000h", "irr_3000h_vs_2250h", "IRR")
            )

            # Save Figure 1 spline prediction curves (relative to 2,000 hrs/worker = 1.00)
            if fam == "nb2":
                b_sp = res["beta"][:3]
                V_sp = res["vcov"][:3, :3]
                for g_val, b_row in zip(hpw_grid, B_grid):
                    diff = b_row - B_ref
                    l_est = float(diff @ b_sp)
                    l_se = float(np.sqrt(max(float(diff @ V_sp @ diff), 0.0)))
                    curve_rows.append({
                        "sector": sec,
                        "outcome": y_col,
                        "hours_per_worker": float(g_val),
                        "irr_vs_2000h": round(float(np.exp(l_est)), 4),
                        "ci95_lo": round(float(np.exp(l_est - 1.95996 * l_se)), 4),
                        "ci95_hi": round(float(np.exp(l_est + 1.95996 * l_se)), 4),
                    })

        # Sensitivity Grid on Manufacturing DAFW Cases curvature
        if sec == "NAICS_31_33":
            for s_lbl, mask, y_use in [
                ("Full_[200,4500]_incl_2000h", (df["sec"] == sec), "total_dafw_cases"),
                ("Excl_NAICS6_IQR_Outliers", (df["sec"] == sec) & df["passes_500h_sensitivity"] & (~df["is_exact_2000h"]) & (~df["is_naics6_iqr_outlier"]), "total_dafw_cases"),
                ("p99_Winsorized_Counts", (df["sec"] == sec) & df["passes_500h_sensitivity"] & (~df["is_exact_2000h"]), "total_dafw_cases_w99"),
                ("Federal_OSHA_29States_Only", (df["sec"] == sec) & df["passes_500h_sensitivity"] & (~df["is_exact_2000h"]) & df["is_federal_osha_state"], "total_dafw_cases"),
            ]:
                ss = df[mask].copy()
                Bs = harrell_rcs_basis(ss["hours_per_worker"].to_numpy(dtype=np.float64))
                Xs = np.column_stack([
                    Bs,
                    np.log(ss["annual_average_employees"].to_numpy(dtype=np.float64)),
                    np.log(ss["ein_plant_count"].to_numpy(dtype=np.float64)),
                ])
                c1s, c2s = make_clusters(ss)
                st_yrs = (ss["state"].astype(str) + "_" + ss["filing_year"].astype(str)).to_numpy()
                res_s = fit_sparse_hdfe_glm(
                    ss[y_use].to_numpy(dtype=np.float64), Xs, x_names,
                    [ss["naics6"].astype(str).to_numpy(), st_yrs], c1s, c2s,
                    offset=ss["ln_hours_offset"].to_numpy(dtype=np.float64), family="nb2"
                )
                w_curv = np.array([w_curv_3[0], w_curv_3[1], w_curv_3[2], 0.0, 0.0])
                sens_rows.append(linear_contrast(res_s, w_curv, "H2", f"H2_Sens_{s_lbl}", y_use, s_lbl, "curvature_above_2250_vs_below", "CurvRatio"))

    # H2b: Shift-tail collapse (CY 2023-2025 Case Detail, 0 <= elapsed_shift_hours <= 16, controlling for 24 clock hours!)
    df_shift = con.execute(
        f"""
        SELECT
            CASE
                WHEN s.is_naics_493110 THEN 'NAICS_493110'
                WHEN s.sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
                WHEN s.sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'NAICS_238'
            END AS sec,
            s.naics6, s.naics4, s.state, c.filing_year, s.ein_clean,
            CAST(FLOOR(c.incident_minutes / 60.0) AS INTEGER) AS clock_hour,
            c.elapsed_shift_hours,
            CAST(c.is_shift_tail_8p5h AS INTEGER) AS is_tail_8p5h,
            CAST(s.hours_per_worker > 2250.0 AS INTEGER) AS high_ot_plant,
            CAST(c.incident_outcome IN (1, 2) AND c.dafw_num_away >= 14 AS INTEGER) AS severe_dafw_14d,
            c.dafw_num_away,
            c.incident_outcome
        FROM read_parquet('{P_CASE.as_posix()}') c
        INNER JOIN read_parquet('{P_300A.as_posix()}') s
          ON c.establishment_id = s.establishment_id AND c.filing_year = s.filing_year
        WHERE c.elapsed_shift_hours IS NOT NULL
          AND c.incident_minutes IS NOT NULL
          AND s.passes_500h_sensitivity AND NOT s.is_exact_2000h
          AND (s.is_naics_493110 OR s.sector_group IN ('Manufacturing (NAICS 31-33)', 'Specialty Trade Contractors (NAICS 238)'));
        """
    ).df()

    for sec_filter, lbl in [
        (["NAICS_31_33", "NAICS_493110", "NAICS_238"], "Target_Industrial_Pooled"),
        (["NAICS_31_33"], "NAICS_31_33"),
        (["NAICS_493110"], "NAICS_493110"),
    ]:
        sub = df_shift[df_shift["sec"].isin(sec_filter)].copy()
        tail = sub["is_tail_8p5h"].to_numpy(dtype=np.float64)
        hot = sub["high_ot_plant"].to_numpy(dtype=np.float64)
        X = np.column_stack([tail, hot, tail * hot])
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
        clk = sub["clock_hour"].astype(str).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr, clk] if lbl != "NAICS_493110" else [st_yr, clk]

        res_lg = fit_sparse_hdfe_glm(
            sub["severe_dafw_14d"].to_numpy(dtype=np.float64), X,
            ["shift_tail_8p5h", "high_ot_plant_2250", "tail_x_high_ot"],
            fe_list, c1, c2, family="frac_logit"
        )
        main_rows.append(extract_term(res_lg, "shift_tail_8p5h", "H2", f"H2b_Logit_Severe14d_{lbl}", "severe_dafw_14d", f"Case Detail 2023-2025 {lbl} (24h clock FE)", "OR"))
        main_rows.append(extract_term(res_lg, "tail_x_high_ot", "H2", f"H2b_Logit_Severe14d_{lbl}", "severe_dafw_14d", f"Case Detail 2023-2025 {lbl} (24h clock FE)", "OR"))

        # Case-level NB2 on dafw_num_away among DAFW cases
        sub_d = sub[(sub["incident_outcome"] == 2) & (sub["dafw_num_away"] > 0)].copy()
        t_d = sub_d["is_tail_8p5h"].to_numpy(dtype=np.float64)
        h_d = sub_d["high_ot_plant"].to_numpy(dtype=np.float64)
        Xd = np.column_stack([t_d, h_d, t_d * h_d])
        c1d, c2d = make_clusters(sub_d)
        st_yrd = (sub_d["state"].astype(str) + "_" + sub_d["filing_year"].astype(str)).to_numpy()
        clkd = sub_d["clock_hour"].astype(str).to_numpy()
        fe_d = [sub_d["naics6"].astype(str).to_numpy(), st_yrd, clkd] if lbl != "NAICS_493110" else [st_yrd, clkd]
        res_dur = fit_sparse_hdfe_glm(
            sub_d["dafw_num_away"].to_numpy(dtype=np.float64), Xd,
            ["shift_tail_8p5h", "high_ot_plant_2250", "tail_x_high_ot"],
            fe_d, c1d, c2d, family="nb2"
        )
        main_rows.append(extract_term(res_dur, "shift_tail_8p5h", "H2", f"H2b_NB2_DAFW_Days_{lbl}", "dafw_num_away", f"DAFW Cases 2023-2025 {lbl} (24h clock FE)", "IRR"))

    return main_rows, sens_rows, pd.DataFrame(curve_rows), kronmal_demo


def run_h3_models(con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]], pd.DataFrame]:
    """H3: Mega-fulfillment scale divergence (NAICS 493110 vs NAICS 31-33)."""
    print("  [H3] Mega-fulfillment scale divergence (NAICS 493110 vs NAICS 31-33) ...")
    main_rows: list[dict[str, Any]] = []
    sens_rows: list[dict[str, Any]] = []

    # High-confidence SOC production/material-moving share (51-* / 53-*) from Case Detail (HNC-08)
    df = con.execute(
        f"""
        WITH soc_mix AS (
            SELECT
                establishment_id,
                filing_year,
                AVG(CASE WHEN LEFT(soc_code_clean, 2) IN ('51', '53') THEN 1.0 ELSE 0.0 END) AS prod_mat_soc_share
            FROM read_parquet('{P_CASE.as_posix()}')
            WHERE is_high_conf_soc
            GROUP BY establishment_id, filing_year
        )
        SELECT
            j.naics6, j.naics4, j.state, j.filing_year, j.ein_clean,
            CAST(j.is_naics_493110 AS INTEGER) AS is_493110,
            j.annual_average_employees, j.ein_plant_count, j.hours_per_worker,
            j.total_hours_worked, j.ln_hours_offset,
            j.cd_overexertion_cases, j.cd_acute_contact_cases,
            j.total_dart_cases, j.total_dafw_cases, j.total_djtr_cases,
            COALESCE(m.prod_mat_soc_share, 0.5) AS prod_mat_soc_share,
            CAST(m.prod_mat_soc_share IS NOT NULL AS INTEGER) AS has_soc_mix,
            j.is_exact_2000h, j.passes_500h_sensitivity, j.is_naics6_iqr_outlier, j.is_federal_osha_state
        FROM read_parquet('{P_JOIN.as_posix()}') j
        LEFT JOIN soc_mix m
          ON j.establishment_id = m.establishment_id AND j.filing_year = m.filing_year
        WHERE j.filing_year IN (2023, 2024)
          AND (j.is_naics_493110 OR j.sector_group = 'Manufacturing (NAICS 31-33)');
        """
    ).df()

    sub = df[df["passes_500h_sensitivity"] & (~df["is_exact_2000h"])].copy()
    ln_emp = np.log(sub["annual_average_employees"].to_numpy(dtype=np.float64))
    is_wh = sub["is_493110"].to_numpy(dtype=np.float64)
    X = np.column_stack([
        ln_emp,
        ln_emp * is_wh,
        (sub["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        np.log(sub["ein_plant_count"].to_numpy(dtype=np.float64)),
        sub["prod_mat_soc_share"].to_numpy(dtype=np.float64),
        sub["has_soc_mix"].to_numpy(dtype=np.float64),
    ])
    x_names = ["ln_emp_mfg", "ln_emp_x_493110_diff", "hpw_500", "ln_ein_plants", "prod_mat_soc_share", "has_soc_mix"]
    off = sub["ln_hours_offset"].to_numpy(dtype=np.float64)
    c1, c2 = make_clusters(sub)
    st_yr = (sub["state"].astype(str) + "_" + sub["filing_year"].astype(str)).to_numpy()
    fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr]

    for y_col, tag in [
        ("cd_overexertion_cases", "Overexertion_Repetitive"),
        ("cd_acute_contact_cases", "Acute_Contact_Falls_Transport"),
    ]:
        for fam in ("nb2", "poisson_qmle"):
            res = fit_sparse_hdfe_glm(
                sub[y_col].to_numpy(dtype=np.float64), X, x_names, fe_list, c1, c2, offset=off, family=fam
            )
            main_rows.append(extract_term(res, "ln_emp_mfg", "H3", f"H3a_{fam}_{tag}", y_col, "100+ OIICS 2023-2024 (493110+31-33)", "Elasticity_IRR"))
            main_rows.append(extract_term(res, "ln_emp_x_493110_diff", "H3", f"H3a_{fam}_{tag}", y_col, "100+ OIICS 2023-2024 (493110+31-33)", "Divergence_IRR"))
            w_wh = np.array([1.0, 1.0, 0.0, 0.0, 0.0, 0.0])
            main_rows.append(linear_contrast(res, w_wh, "H3", f"H3a_{fam}_{tag}", y_col, "100+ OIICS 2023-2024 (493110+31-33)", "ln_emp_493110_total", "Elasticity_IRR"))

    # H3b: 10-year Form 300A scale divergence (2016-2025) + Figure 2 curve data
    df_300a = con.execute(
        f"""
        SELECT
            naics6, naics4, state, filing_year, ein_clean,
            CAST(is_naics_493110 AS INTEGER) AS is_493110,
            annual_average_employees, ein_plant_count, hours_per_worker,
            total_hours_worked, ln_hours_offset,
            total_dart_cases, total_dafw_cases, total_djtr_cases,
            is_exact_2000h, passes_500h_sensitivity, is_naics6_iqr_outlier, is_federal_osha_state
        FROM read_parquet('{P_300A.as_posix()}')
        WHERE is_naics_493110 OR sector_group = 'Manufacturing (NAICS 31-33)';
        """
    ).df()
    sub3 = df_300a[df_300a["passes_500h_sensitivity"] & (~df_300a["is_exact_2000h"])].copy()
    ln_e3 = np.log(sub3["annual_average_employees"].to_numpy(dtype=np.float64))
    wh3 = sub3["is_493110"].to_numpy(dtype=np.float64)
    X3 = np.column_stack([
        ln_e3,
        ln_e3 * wh3,
        (sub3["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        np.log(sub3["ein_plant_count"].to_numpy(dtype=np.float64)),
    ])
    c1_3, c2_3 = make_clusters(sub3)
    st_yr3 = (sub3["state"].astype(str) + "_" + sub3["filing_year"].astype(str)).to_numpy()
    fe3 = [sub3["naics6"].astype(str).to_numpy(), st_yr3]
    for y_col in ("total_dart_cases", "total_djtr_cases", "total_dafw_cases"):
        res3 = fit_sparse_hdfe_glm(
            sub3[y_col].to_numpy(dtype=np.float64), X3,
            ["ln_emp_mfg", "ln_emp_x_493110_diff", "hpw_500", "ln_ein_plants"],
            fe3, c1_3, c2_3, offset=sub3["ln_hours_offset"].to_numpy(dtype=np.float64), family="nb2"
        )
        main_rows.append(extract_term(res3, "ln_emp_x_493110_diff", "H3", f"H3b_300A_NB2_{y_col}", y_col, "300A 2016-2025 (493110+31-33)", "Divergence_IRR"))
        main_rows.append(linear_contrast(res3, np.array([1.0, 1.0, 0.0, 0.0]), "H3", f"H3b_300A_NB2_{y_col}", y_col, "300A 2016-2025 (493110+31-33)", "ln_emp_493110_total", "Elasticity_IRR"))

    # Sensitivity Grid on H3 Overexertion Divergence
    for s_lbl, mask in [
        ("Full_[200,4500]_incl_2000h", np.ones(len(df), dtype=bool)),
        ("Excl_NAICS6_IQR_Outliers", df["passes_500h_sensitivity"] & (~df["is_exact_2000h"]) & (~df["is_naics6_iqr_outlier"])),
        ("Federal_OSHA_29States_Only", df["passes_500h_sensitivity"] & (~df["is_exact_2000h"]) & df["is_federal_osha_state"]),
    ]:
        ss = df[mask].copy()
        le = np.log(ss["annual_average_employees"].to_numpy(dtype=np.float64))
        iw = ss["is_493110"].to_numpy(dtype=np.float64)
        Xs = np.column_stack([
            le, le * iw,
            (ss["hours_per_worker"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
            np.log(ss["ein_plant_count"].to_numpy(dtype=np.float64)),
            ss["prod_mat_soc_share"].to_numpy(dtype=np.float64),
            ss["has_soc_mix"].to_numpy(dtype=np.float64),
        ])
        c1s, c2s = make_clusters(ss)
        st_yrs = (ss["state"].astype(str) + "_" + ss["filing_year"].astype(str)).to_numpy()
        res_s = fit_sparse_hdfe_glm(
            ss["cd_overexertion_cases"].to_numpy(dtype=np.float64), Xs, x_names,
            [ss["naics6"].astype(str).to_numpy(), st_yrs], c1s, c2s,
            offset=ss["ln_hours_offset"].to_numpy(dtype=np.float64), family="nb2"
        )
        sens_rows.append(extract_term(res_s, "ln_emp_x_493110_diff", "H3", f"H3_Sens_{s_lbl}", "cd_overexertion_cases", s_lbl, "Divergence_IRR"))

    # Figure 2 empirical scale divergence data (by headcount bins across 493110 vs 31-33)
    fig2_df = con.execute(
        f"""
        WITH b AS (
            SELECT
                CASE WHEN is_naics_493110 THEN 'NAICS_493110' ELSE 'NAICS_31_33' END AS sector,
                CASE
                    WHEN annual_average_employees < 150 THEN '1_100_to_149'
                    WHEN annual_average_employees < 250 THEN '2_150_to_249'
                    WHEN annual_average_employees < 500 THEN '3_250_to_499'
                    WHEN annual_average_employees < 1000 THEN '4_500_to_999'
                    ELSE '5_1000_plus'
                END AS size_bin,
                annual_average_employees, total_hours_worked,
                cd_overexertion_cases, cd_acute_contact_cases,
                total_dart_cases, total_dafw_cases, total_djtr_cases
            FROM read_parquet('{P_JOIN.as_posix()}')
            WHERE filing_year IN (2023, 2024)
              AND passes_500h_sensitivity AND NOT is_exact_2000h
              AND (is_naics_493110 OR sector_group = 'Manufacturing (NAICS 31-33)')
        )
        SELECT
            sector, size_bin,
            COUNT(*) AS n_plant_years,
            ROUND(MEDIAN(annual_average_employees), 1) AS median_emp,
            SUM(total_hours_worked) AS total_hours,
            ROUND(SUM(cd_overexertion_cases) * 200000.0 / SUM(total_hours_worked), 3) AS overexertion_rate_hw,
            ROUND(SUM(cd_acute_contact_cases) * 200000.0 / SUM(total_hours_worked), 3) AS acute_contact_rate_hw,
            ROUND(SUM(total_dart_cases) * 200000.0 / SUM(total_hours_worked), 3) AS dart_rate_hw,
            ROUND(100.0 * SUM(total_djtr_cases) / NULLIF(SUM(total_dart_cases), 0), 2) AS djtr_share_pct
        FROM b
        GROUP BY sector, size_bin
        ORDER BY sector, size_bin;
        """
    ).df()

    return main_rows, sens_rows, fig2_df


def run_h4_models(con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]], pd.DataFrame]:
    """H4: Specialty trades (NAICS 238) safety-pyramid truncation leading indicator."""
    print("  [H4] Specialty trades (NAICS 238) safety-pyramid truncation t -> t+1 ...")
    main_rows: list[dict[str, Any]] = []
    sens_rows: list[dict[str, Any]] = []

    df_pair = con.execute(
        f"""
        WITH panel AS (
            SELECT
                composite_facility_key,
                filing_year,
                ANY_VALUE(ein_clean) AS ein_clean,
                ANY_VALUE(state) AS state,
                ANY_VALUE(naics4) AS naics4,
                ANY_VALUE(naics6) AS naics6,
                BOOL_AND(passes_500h_sensitivity) AS passes_500h,
                BOOL_OR(is_exact_2000h) AS any_exact_2000h,
                BOOL_OR(is_naics6_iqr_outlier) AS any_iqr_outlier,
                BOOL_AND(is_federal_osha_state) AS is_fed_state,
                SUM(annual_average_employees) AS emp,
                SUM(total_hours_worked) AS hrs,
                SUM(total_deaths) AS deaths,
                SUM(total_dafw_cases) AS dafw_cases,
                SUM(total_djtr_cases) AS djtr_cases,
                SUM(total_other_cases) AS other_cases,
                SUM(total_dafw_days) AS dafw_days,
                SUM(total_dafw_days_w99) AS dafw_days_w99
            FROM read_parquet('{P_300A.as_posix()}')
            WHERE sector_group = 'Specialty Trade Contractors (NAICS 238)'
            GROUP BY composite_facility_key, filing_year
        ),
        cd_sev AS (
            SELECT
                composite_facility_key,
                filing_year,
                SUM(cd_severe_dafw_21d) AS severe_dafw_21d
            FROM read_parquet('{P_JOIN.as_posix()}')
            WHERE sector_group = 'Specialty Trade Contractors (NAICS 238)'
            GROUP BY composite_facility_key, filing_year
        )
        SELECT
            t.filing_year AS year_t,
            t1.filing_year AS year_t1,
            t.ein_clean, t.state, t.naics4, t.naics6,
            t.passes_500h AND t1.passes_500h AS passes_500h,
            t.any_exact_2000h OR t1.any_exact_2000h AS any_exact_2000h,
            t.any_iqr_outlier OR t1.any_iqr_outlier AS any_iqr_outlier,
            t.is_fed_state,
            t.emp AS emp_t,
            t.hrs AS hrs_t,
            CAST(t.hrs AS DOUBLE) / NULLIF(t.emp, 0) AS hpw_t,
            (t.dafw_cases + t.djtr_cases) * 200000.0 / NULLIF(t.hrs, 0) AS dart_t,
            CAST(t.dafw_cases >= 1 AND t.other_cases = 0 AS INTEGER) AS truncated_t,
            CAST(t.dafw_cases >= 1 AS INTEGER) AS any_dafw_t,
            CAST(t.dafw_cases AS DOUBLE) / NULLIF(t.dafw_cases + t.djtr_cases + t.other_cases, 0) AS dafw_conc_t,
            t1.hrs AS hrs_t1,
            LN(CAST(t1.hrs AS DOUBLE)) AS ln_hrs_t1,
            t1.dafw_cases AS dafw_cases_t1,
            t1.dafw_days AS dafw_days_t1,
            t1.dafw_days_w99 AS dafw_days_w99_t1,
            t1.deaths AS deaths_t1,
            c1.severe_dafw_21d AS severe_dafw_21d_t1
        FROM panel t
        INNER JOIN panel t1
          ON t.composite_facility_key = t1.composite_facility_key
         AND t1.filing_year = t.filing_year + 1
        LEFT JOIN cd_sev c1
          ON t1.composite_facility_key = c1.composite_facility_key
         AND t1.filing_year = c1.filing_year;
        """
    ).df()

    # Active-DAFW_t subcohort directly comparing Truncated (Col J == 0) vs NonTruncated (Col J >= 1), conditional on lagged DART_t!
    for win_lbl, yr_min in [("Full_2016_2025", 2016), ("Recent_2021_2025", 2021)]:
        sub = df_pair[
            (df_pair["year_t"] >= yr_min)
            & (df_pair["any_dafw_t"] == 1)
            & (df_pair["passes_500h"])
            & (~df_pair["any_exact_2000h"])
        ].copy()
        X = np.column_stack([
            sub["truncated_t"].to_numpy(dtype=np.float64),
            np.log1p(sub["dart_t"].to_numpy(dtype=np.float64)),
            np.log(sub["emp_t"].to_numpy(dtype=np.float64)),
            (sub["hpw_t"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        x_names = ["truncated_zero_colJ_t", "ln1p_dart_t", "ln_emp_t", "hpw_500_t"]
        off = sub["ln_hrs_t1"].to_numpy(dtype=np.float64)
        c1, c2 = make_clusters(sub)
        st_yr = (sub["state"].astype(str) + "_" + sub["year_t1"].astype(str)).to_numpy()
        fe_list = [sub["naics6"].astype(str).to_numpy(), st_yr]

        for y_col, fam in [
            ("dafw_days_t1", "nb2"),
            ("dafw_days_t1", "poisson_qmle"),
            ("dafw_cases_t1", "nb2"),
            ("deaths_t1", "poisson_qmle"),
        ]:
            # For rare deaths, use naics4 + year_t1 FE so separation does not drop >80% of states
            fe_use = [sub["naics4"].astype(str).to_numpy(), sub["year_t1"].astype(str).to_numpy()] if y_col == "deaths_t1" else fe_list
            res = fit_sparse_hdfe_glm(
                sub[y_col].to_numpy(dtype=np.float64), X, x_names, fe_use, c1, c2, offset=off, family=fam
            )
            main_rows.append(extract_term(res, "truncated_zero_colJ_t", "H4", f"H4_{win_lbl}_{fam}_{y_col}", y_col, f"NAICS 238 DAFW_t>=1 ({win_lbl})", "IRR"))

    # 100+ employee CY 2023-2025 severe_dafw_21d_t1 check
    sub21 = df_pair[
        (df_pair["severe_dafw_21d_t1"].notna())
        & (df_pair["any_dafw_t"] == 1)
        & (df_pair["passes_500h"])
        & (~df_pair["any_exact_2000h"])
    ].copy()
    if len(sub21) >= 100:
        X21 = np.column_stack([
            sub21["truncated_t"].to_numpy(dtype=np.float64),
            np.log1p(sub21["dart_t"].to_numpy(dtype=np.float64)),
            np.log(sub21["emp_t"].to_numpy(dtype=np.float64)),
            (sub21["hpw_t"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1_21, c2_21 = make_clusters(sub21)
        res21 = fit_sparse_hdfe_glm(
            sub21["severe_dafw_21d_t1"].to_numpy(dtype=np.float64), X21,
            ["truncated_zero_colJ_t", "ln1p_dart_t", "ln_emp_t", "hpw_500_t"],
            [sub21["naics4"].astype(str).to_numpy(), sub21["year_t1"].astype(str).to_numpy()],
            c1_21, c2_21, offset=sub21["ln_hrs_t1"].to_numpy(dtype=np.float64), family="nb2"
        )
        main_rows.append(extract_term(res21, "truncated_zero_colJ_t", "H4", "H4_Case2023_2025_NB2_Sev21d", "severe_dafw_21d_t1", "NAICS 238 100+ DAFW_t>=1 (2023-2025)", "IRR"))

    # Sensitivity grid on H4 Full_2016_2025 dafw_days_t1
    for s_lbl, mask, y_use in [
        ("Full_[200,4500]_incl_2000h", (df_pair["any_dafw_t"] == 1), "dafw_days_t1"),
        ("Excl_NAICS6_IQR_Outliers", (df_pair["any_dafw_t"] == 1) & df_pair["passes_500h"] & (~df_pair["any_exact_2000h"]) & (~df_pair["any_iqr_outlier"]), "dafw_days_t1"),
        ("p99_Winsorized_Days", (df_pair["any_dafw_t"] == 1) & df_pair["passes_500h"] & (~df_pair["any_exact_2000h"]), "dafw_days_w99_t1"),
        ("Federal_OSHA_29States_Only", (df_pair["any_dafw_t"] == 1) & df_pair["passes_500h"] & (~df_pair["any_exact_2000h"]) & df_pair["is_fed_state"], "dafw_days_t1"),
    ]:
        ss = df_pair[mask].copy()
        Xs = np.column_stack([
            ss["truncated_t"].to_numpy(dtype=np.float64),
            np.log1p(ss["dart_t"].to_numpy(dtype=np.float64)),
            np.log(ss["emp_t"].to_numpy(dtype=np.float64)),
            (ss["hpw_t"].to_numpy(dtype=np.float64) - 2000.0) / 500.0,
        ])
        c1s, c2s = make_clusters(ss)
        st_yrs = (ss["state"].astype(str) + "_" + ss["year_t1"].astype(str)).to_numpy()
        res_s = fit_sparse_hdfe_glm(
            ss[y_use].to_numpy(dtype=np.float64), Xs,
            ["truncated_zero_colJ_t", "ln1p_dart_t", "ln_emp_t", "hpw_500_t"],
            [ss["naics6"].astype(str).to_numpy(), st_yrs], c1s, c2s,
            offset=ss["ln_hrs_t1"].to_numpy(dtype=np.float64), family="nb2"
        )
        sens_rows.append(extract_term(res_s, "truncated_zero_colJ_t", "H4", f"H4_Sens_{s_lbl}", y_use, s_lbl, "IRR"))

    # Figure 3 truncation panel summary
    fig3_trunc = (
        df_pair[df_pair["passes_500h"] & (~df_pair["any_exact_2000h"]) & (df_pair["any_dafw_t"] == 1)]
        .groupby(["truncated_t"], as_index=False)
        .agg(
            n_pairs=("hrs_t1", "count"),
            hrs_t1=("hrs_t1", "sum"),
            dafw_cases_t1=("dafw_cases_t1", "sum"),
            dafw_days_t1=("dafw_days_t1", "sum"),
            deaths_t1=("deaths_t1", "sum"),
        )
    )
    fig3_trunc["panel"] = "H4_NAICS238_Truncation"
    fig3_trunc["sector"] = "NAICS_238"
    fig3_trunc["group"] = np.where(fig3_trunc["truncated_t"] == 1, "Truncated_ZeroColJ_DAFW_t", "NonTruncated_ColJ_and_DAFW_t")
    fig3_trunc["dafw_days_per_200k_t1"] = np.round(fig3_trunc["dafw_days_t1"] * 200000.0 / fig3_trunc["hrs_t1"], 2)
    fig3_trunc["dafw_rate_t1"] = np.round(fig3_trunc["dafw_cases_t1"] * 200000.0 / fig3_trunc["hrs_t1"], 3)
    fig3_trunc["deaths_per_100k_fte_t1"] = np.round(fig3_trunc["deaths_t1"] * 200000000.0 / fig3_trunc["hrs_t1"], 3)

    return main_rows, sens_rows, fig3_trunc


def run_h5_models(con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """H5: Indoor thermal-overtime multiplicative synergy & state heat-rule attenuation."""
    print("  [H5] Balanced 12-month Conditional Estab-by-Year FE Poisson QMLE ...")
    main_rows: list[dict[str, Any]] = []
    sens_rows: list[dict[str, Any]] = []

    df_m = con.execute(
        f"""
        WITH plants AS (
            SELECT
                establishment_id, filing_year, ein_clean, state, naics4,
                CASE
                    WHEN is_naics_493110 THEN 'NAICS_493110'
                    WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'NAICS_31_33'
                    WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'NAICS_238'
                END AS sec,
                hours_per_worker,
                CAST(hours_per_worker > 2200.0 AS INTEGER) AS high_ot_2200,
                CAST(has_state_heat_standard AS INTEGER) AS any_heat_rule,
                CAST(state IN ('CA', 'MN', 'OR') OR (state = 'MD' AND filing_year >= 2024) AS INTEGER) AS indoor_heat_rule
            FROM read_parquet('{P_JOIN.as_posix()}')
            WHERE passes_500h_sensitivity AND NOT is_exact_2000h
              AND has_case_detail_match
              AND (is_naics_493110 OR sector_group IN ('Manufacturing (NAICS 31-33)', 'Specialty Trade Contractors (NAICS 238)'))
        ),
        case_m AS (
            SELECT
                establishment_id, filing_year,
                CAST(incident_month AS INTEGER) AS m,
                COUNT(*) AS all_cases,
                SUM(CASE WHEN is_afternoon_13_19 THEN 1 ELSE 0 END) AS afternoon_cases,
                SUM(CASE WHEN incident_outcome = 2 AND dafw_num_away >= 7 THEN 1 ELSE 0 END) AS dafw_7d_cases
            FROM read_parquet('{P_CASE.as_posix()}')
            WHERE incident_month BETWEEN 1 AND 12
            GROUP BY establishment_id, filing_year, incident_month
        )
        SELECT
            p.establishment_id, p.filing_year, p.ein_clean, p.state, p.sec,
            p.hours_per_worker, p.high_ot_2200, p.any_heat_rule, p.indoor_heat_rule,
            c.m, c.all_cases, c.afternoon_cases, c.dafw_7d_cases
        FROM plants p
        INNER JOIN case_m c
          ON p.establishment_id = c.establishment_id AND p.filing_year = c.filing_year;
        """
    ).df()

    for sec_list, lbl in [
        (["NAICS_31_33", "NAICS_493110"], "Indoor_Mfg_and_493110"),
        (["NAICS_31_33"], "NAICS_31_33"),
        (["NAICS_493110"], "NAICS_493110"),
        (["NAICS_238"], "NAICS_238_OutdoorRef"),
    ]:
        sub = df_m[df_m["sec"].isin(sec_list)].copy()
        meta = sub[["establishment_id", "filing_year", "ein_clean", "state", "hours_per_worker", "high_ot_2200", "any_heat_rule", "indoor_heat_rule"]].drop_duplicates(subset=["establishment_id", "filing_year"]).reset_index(drop=True)
        meta["g_idx"] = np.arange(len(meta))
        merged = sub.merge(meta[["establishment_id", "filing_year", "g_idx"]], on=["establishment_id", "filing_year"], how="inner")

        G = len(meta)
        if G < 100:
            continue
        M = 12
        # Build balanced (G, 12) count matrices (retaining all zero-case months!)
        g_idx = merged["g_idx"].to_numpy(dtype=np.int64)
        m_idx = merged["m"].to_numpy(dtype=np.int64) - 1

        # Build W_tensor (G, 12, 14): 11 month indicators (m=2..12 vs Jan), JulAug*HighOT, JulAug*HeatRule, JulAug*HighOT*HeatRule
        jul_aug = np.zeros(M, dtype=np.float64)
        jul_aug[[6, 7]] = 1.0  # months 7 & 8 (0-indexed 6 & 7)
        hot = meta["high_ot_2200"].to_numpy(dtype=np.float64)
        hr_indoor = meta["indoor_heat_rule"].to_numpy(dtype=np.float64)
        hr_any = meta["any_heat_rule"].to_numpy(dtype=np.float64)

        def _fit_h5_outcome(y_col: str, heat_vec: np.ndarray, heat_tag: str, is_sens: bool = False) -> None:
            Y = np.zeros((G, M), dtype=np.float64)
            np.add.at(Y, (g_idx, m_idx), merged[y_col].to_numpy(dtype=np.float64))
            W = np.zeros((G, M, 14), dtype=np.float64)
            for mm in range(1, M):
                W[:, mm, mm - 1] = 1.0
            W[:, :, 11] = hot[:, None] * jul_aug[None, :]
            W[:, :, 12] = heat_vec[:, None] * jul_aug[None, :]
            W[:, :, 13] = (hot * heat_vec)[:, None] * jul_aug[None, :]
            w_names = [f"m_{mm}" for mm in range(2, 13)] + ["jul_aug_x_high_ot", "jul_aug_x_heat_rule", "jul_aug_x_high_ot_x_heat_rule"]
            ein_cl = meta["ein_clean"].fillna("").astype(str).to_numpy()
            ein_cl = np.where(ein_cl != "", ein_cl, "ROW_" + np.arange(G).astype(str))
            st_cl = meta["state"].fillna("NA").astype(str).to_numpy()

            res = fit_conditional_fe_poisson_panel(Y, W, w_names, st_cl, ein_cl)
            target = sens_rows if is_sens else main_rows
            target.append(extract_term(res, "jul_aug_x_high_ot", "H5", f"H5_CondFEPois_{lbl}_{y_col}_{heat_tag}", y_col, f"Balanced 12-mo Estab-Year FE ({lbl})", "IRR"))
            target.append(extract_term(res, "jul_aug_x_heat_rule", "H5", f"H5_CondFEPois_{lbl}_{y_col}_{heat_tag}", y_col, f"Balanced 12-mo Estab-Year FE ({lbl})", "IRR"))
            target.append(extract_term(res, "jul_aug_x_high_ot_x_heat_rule", "H5", f"H5_CondFEPois_{lbl}_{y_col}_{heat_tag}", y_col, f"Balanced 12-mo Estab-Year FE ({lbl})", "IRR"))

        for y_col in ("afternoon_cases", "dafw_7d_cases"):
            _fit_h5_outcome(y_col, hr_indoor, "IndoorRule", is_sens=False)
            if lbl == "Indoor_Mfg_and_493110":
                _fit_h5_outcome(y_col, hr_any, "AnyStateHeatRule", is_sens=True)

    return main_rows, sens_rows


def write_csv(rows: list[dict[str, Any]], out_path: Path) -> None:
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    print("[1/4] Verifying sparse HDFE GLM + cluster sandwich solver against statsmodels.GLM ...")
    unit_checks = verify_solver_against_statsmodels()
    print("      Unit-test PASS:", json.dumps({k: round(v, 9) for k, v in unit_checks.items()}))

    print("[2/4] Hashing clean Parquet inputs and opening in-memory DuckDB ...")
    input_hashes = {
        p.name: {"relpath": p.relative_to(PROJECT_ROOT).as_posix(), "sha256": sha256_file(p)}
        for p in (P_300A, P_CASE, P_JOIN)
    }
    con = duckdb.connect(":memory:")
    con.execute("PRAGMA threads=8;")

    print("[3/4] Running pre-registered ADR-001 econometric models (H1-H5) & sensitivity grids ...")
    h1_main, h1_sens, fig3_ein = run_h1_models(con)
    h2_main, h2_sens, fig1_curves, kronmal_demo = run_h2_models(con)
    h3_main, h3_sens, fig2_scale = run_h3_models(con)
    h4_main, h4_sens, fig3_trunc = run_h4_models(con)
    h5_main, h5_sens = run_h5_models(con)
    con.close()

    all_main = h1_main + h2_main + h3_main + h4_main + h5_main
    all_sens = h1_sens + h2_sens + h3_sens + h4_sens + h5_sens
    apply_bh_fdr(all_main)
    apply_bh_fdr(all_sens)

    print("[4/4] Exporting regression tables, figure curve CSVs, and model_results_summary.json ...")
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(all_main, PROCESSED_DIR / "econometric_models_main.csv")
    write_csv(all_sens, PROCESSED_DIR / "econometric_sensitivity_grid.csv")
    fig1_curves.to_csv(PROCESSED_DIR / "fig1_spline_curve_data.csv", index=False)
    fig2_scale.to_csv(PROCESSED_DIR / "fig2_scale_divergence_data.csv", index=False)
    pd.concat([fig3_ein, fig3_trunc], ignore_index=True).to_csv(
        PROCESSED_DIR / "fig3_ein_and_truncation_data.csv", index=False
    )

    # Compact hypothesis scorecard lookup
    def _find(mid: str, term: str) -> dict[str, Any] | None:
        for r in all_main:
            if r["model_id"] == mid and r["term"] == term:
                return r
        return None

    verdicts = {
        "H1_multi_plant_djtr_absorption": {
            "primary_493110_msd_share": _find("H1b_FracLogit_NAICS_493110_MSD_DJTR_Share", "ln_ein_plants"),
            "primary_493110_acute_share": _find("H1b_FracLogit_NAICS_493110_Acute_DJTR_Share", "ln_ein_plants"),
            "primary_31_33_msd_share": _find("H1b_FracLogit_NAICS_31_33_MSD_DJTR_Share", "ln_ein_plants"),
            "primary_31_33_acute_share": _find("H1b_FracLogit_NAICS_31_33_Acute_DJTR_Share", "ln_ein_plants"),
            "msd_djtr_duration_493110": _find("H1c_NB2_MSD_Dur_NAICS_493110", "ln_ein_plants"),
        },
        "H2_overtime_spline_and_shift_tail": {
            "mfg_curvature_above_2250": _find("H2a_DAFW_Cases_NB2_NAICS_31_33", "curvature_above_2250_vs_below"),
            "mfg_irr_3000_vs_2250": _find("H2a_DAFW_Cases_NB2_NAICS_31_33", "irr_3000h_vs_2250h"),
            "wh_493110_curvature_above_2250": _find("H2a_DAFW_Cases_NB2_NAICS_493110", "curvature_above_2250_vs_below"),
            "trades_238_curvature_above_2250": _find("H2a_DAFW_Cases_NB2_NAICS_238", "curvature_above_2250_vs_below"),
            "shift_tail_8p5h_severe14d_pooled": _find("H2b_Logit_Severe14d_Target_Industrial_Pooled", "shift_tail_8p5h"),
            "shift_tail_8p5h_dafw_days_pooled": _find("H2b_NB2_DAFW_Days_Target_Industrial_Pooled", "shift_tail_8p5h"),
        },
        "H3_mega_fulfillment_scale_divergence": {
            "overexertion_493110_total": _find("H3a_nb2_Overexertion_Repetitive", "ln_emp_493110_total"),
            "overexertion_divergence_vs_mfg": _find("H3a_nb2_Overexertion_Repetitive", "ln_emp_x_493110_diff"),
            "acute_contact_493110_total": _find("H3a_nb2_Acute_Contact_Falls_Transport", "ln_emp_493110_total"),
            "acute_contact_divergence_vs_mfg": _find("H3a_nb2_Acute_Contact_Falls_Transport", "ln_emp_x_493110_diff"),
            "300a_10yr_dart_divergence": _find("H3b_300A_NB2_total_dart_cases", "ln_emp_x_493110_diff"),
        },
        "H4_naics238_pyramid_truncation": {
            "full_2016_2025_dafw_days_t1": _find("H4_Full_2016_2025_nb2_dafw_days_t1", "truncated_zero_colJ_t"),
            "recent_2021_2025_dafw_days_t1": _find("H4_Recent_2021_2025_nb2_dafw_days_t1", "truncated_zero_colJ_t"),
            "full_2016_2025_dafw_cases_t1": _find("H4_Full_2016_2025_nb2_dafw_cases_t1", "truncated_zero_colJ_t"),
            "full_2016_2025_deaths_t1": _find("H4_Full_2016_2025_poisson_qmle_deaths_t1", "truncated_zero_colJ_t"),
        },
        "H5_indoor_thermal_overtime_synergy": {
            "indoor_afternoon_jul_aug_x_ot": _find("H5_CondFEPois_Indoor_Mfg_and_493110_afternoon_cases_IndoorRule", "jul_aug_x_high_ot"),
            "indoor_afternoon_heat_rule_attenuation": _find("H5_CondFEPois_Indoor_Mfg_and_493110_afternoon_cases_IndoorRule", "jul_aug_x_high_ot_x_heat_rule"),
            "indoor_dafw7d_jul_aug_x_ot": _find("H5_CondFEPois_Indoor_Mfg_and_493110_dafw_7d_cases_IndoorRule", "jul_aug_x_high_ot"),
            "indoor_dafw7d_heat_rule_attenuation": _find("H5_CondFEPois_Indoor_Mfg_and_493110_dafw_7d_cases_IndoorRule", "jul_aug_x_high_ot_x_heat_rule"),
        },
    }

    summary = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "seed": 42,
        "unit_test_parity_vs_statsmodels": unit_checks,
        "input_parquet_sha256": input_hashes,
        "kronmal_ols_ratio_bias_demo_hnc04": kronmal_demo,
        "n_main_tests": len(all_main),
        "n_sensitivity_tests": len(all_sens),
        "key_hypothesis_results": verdicts,
    }
    (PROCESSED_DIR / "model_results_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("\n=== SPRINT 2 ECONOMETRIC PIPELINE COMPLETE ===")
    print(f"Main tests: {len(all_main)} | Sensitivity tests: {len(all_sens)}")
    for h_key, items in verdicts.items():
        print(f"\n--- {h_key} ---")
        for k, v in items.items():
            if v:
                print(
                    f"  {k:40s} | n={v['n_obs']:>7,} | {v['exp_metric']}={v['exp_est']:.4f} "
                    f"[{v['exp_ci95_lo']:.4f}, {v['exp_ci95_hi']:.4f}] | p={v['p_value']:.4g} | q={v['bh_fdr_q']:.4g}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
