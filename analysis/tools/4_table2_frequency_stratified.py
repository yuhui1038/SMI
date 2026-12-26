"""Reproduce Table 2 (frequency-stratified robustness analysis: Top 20% and Bottom 20%).

Follows the exact filtering, binning, normalization, SMI scaling, and linear regression
protocol used in `analysis/tools/2_analysis.py`:
  1. Filter evaluation triples to `mi > 0`.
  2. Partition by joint co-occurrence probability `P(s,o) = time_s1j1 / time_seqs`:
       - Top 20%:    P(s,o) >= Q_80  (inclusive quantile ties)
       - Bottom 20%: P(s,o) <= Q_20  (inclusive quantile ties)
  3. Within each subset, compute binned log2 metrics (`int(math.log2(x) * 5) / 5`),
     min-max normalize to [0, 1], apply `x ** (1 + 1 / log2(P * 1e9))` for SMI,
     average QA accuracy per non-empty bin, and fit `scipy.stats.linregress`.

Usage (from repo root):
    python analysis/tools/4_table2_frequency_stratified.py
    python analysis/tools/4_table2_frequency_stratified.py \\
        --csv analysis/main_tables/table2_frequency_stratified.csv \\
        --latex /path/to/table2.tex
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
from scipy import stats


REPO_ROOT = Path(__file__).resolve().parents[2]


def normalize_p(model_size_b: float) -> float:
    return math.log2(model_size_b * 1e9)


def normalize_list(values: List[float]) -> List[float]:
    binned = [int(math.log2(v) * 5) / 5 for v in values]
    x_min = min(binned)
    x_max = max(binned)
    if x_max == x_min:
        return [0.0 for _ in binned]
    return [(x - x_min) / (x_max - x_min) for x in binned]


def compute_subset_r2(subset: List[dict], method: str, p_norm: float) -> Tuple[float, int]:
    mode = "time_s1j1" if method == "CO-OCCUR" else "mi"
    metrics = normalize_list([row[mode] for row in subset])
    if method == "SMI":
        exponent = 1.0 + 1.0 / p_norm
        metrics = [x ** exponent for x in metrics]

    bin_sum: Dict[float, float] = {}
    bin_cnt: Dict[float, int] = {}
    for x, row in zip(metrics, subset):
        bin_sum[x] = bin_sum.get(x, 0.0) + row["acc"]
        bin_cnt[x] = bin_cnt.get(x, 0) + 1

    xs = list(bin_sum.keys())
    ys = [bin_sum[k] / bin_cnt[k] for k in xs]
    r_value = stats.linregress(xs, ys).rvalue
    return float(r_value ** 2), len(xs)


def model_family(model: str) -> str:
    if model.startswith("bloom"):
        return "BLOOM"
    if model.startswith("gpt-"):
        return "GPT-NEO"
    if model.startswith("pythia-"):
        return "Pythia"
    if model.startswith("TinyLlama"):
        return "TinyLlama"
    if model.startswith("ours-"):
        return "Ours"
    return "Other"


def display_model_name(model: str) -> str:
    if model.startswith("TinyLlama-1.1B"):
        return "TinyLlama-1.1B"
    return model


def evaluate_model(data_path: Path, model: str, model_size_b: float) -> dict:
    with data_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    data = [row for row in raw if row["mi"] > 0]

    p_so = np.array([row["time_s1j1"] / row["time_seqs"] for row in data], dtype=np.float64)
    q20 = float(np.quantile(p_so, 0.20))
    q80 = float(np.quantile(p_so, 0.80))

    top_subset = [row for row, p in zip(data, p_so) if p >= q80]
    bot_subset = [row for row, p in zip(data, p_so) if p <= q20]
    top_p = [row["time_s1j1"] / row["time_seqs"] for row in top_subset]
    bot_p = [row["time_s1j1"] / row["time_seqs"] for row in bot_subset]

    p_norm = normalize_p(model_size_b)
    top_co, top_co_bins = compute_subset_r2(top_subset, "CO-OCCUR", p_norm)
    top_smi, top_smi_bins = compute_subset_r2(top_subset, "SMI", p_norm)
    bot_co, bot_co_bins = compute_subset_r2(bot_subset, "CO-OCCUR", p_norm)
    bot_smi, bot_smi_bins = compute_subset_r2(bot_subset, "SMI", p_norm)

    return {
        "family": model_family(model),
        "model": model,
        "model_size_b": model_size_b,
        "n_mi_gt_0": len(data),
        "top20_n": len(top_subset),
        "top20_r2_cooccur": top_co,
        "top20_r2_smi": top_smi,
        "top20_cooccur_bins": top_co_bins,
        "top20_smi_bins": top_smi_bins,
        "top20_p_min": min(top_p),
        "top20_p_max": max(top_p),
        "top20_p_range": f"[{min(top_p):.2e}, {max(top_p):.2e}]",
        "bottom20_n": len(bot_subset),
        "bottom20_r2_cooccur": bot_co,
        "bottom20_r2_smi": bot_smi,
        "bottom20_cooccur_bins": bot_co_bins,
        "bottom20_smi_bins": bot_smi_bins,
        "bottom20_p_min": min(bot_p),
        "bottom20_p_max": max(bot_p),
        "bottom20_p_range": f"[{min(bot_p):.2e}, {max(bot_p):.2e}]",
    }


def render_latex(rows: List[dict], double_column: bool = True) -> str:
    env = "table*" if double_column else "table"
    width_cmd = r"\textwidth" if double_column else r"\linewidth"
    lines = [
        rf"\begin{{{env}}}[t]",
        r"\centering",
        (
            r"\caption{Frequency-stratified robustness analysis across high-frequency "
            r"(top 20\%, $P(s,o) \ge Q_{80}$) and low-frequency (bottom 20\%, $P(s,o) \le Q_{20}$) "
            r"evaluation subsets (retaining inclusive quantile ties after filtering $I(s,o) > 0$). "
            r"$R^2$ scores are reported for CO-OCCUR and SMI. "
            r"$^\dagger$For BLOOM models on ROOTS, the bottom 20\% subset contains only integer "
            r"co-occurrence counts $\{1, 2, 3\}$, yielding only 3 discrete CO-OCCUR bins "
            r"(1 residual degree of freedom) and inflating the linear regression $R^2$.}"
        ),
        r"\label{tab:low_frequency_robustness}",
        r"\setlength{\tabcolsep}{4pt}",
        rf"\resizebox{{{width_cmd}}}{{!}}{{%",
        r"\begin{tabular}{lcccccc}",
        r"\toprule",
        (
            r" & \multicolumn{3}{c}{\textbf{Top 20\% ($P(s,o) \ge Q_{80}$)}} "
            r"& \multicolumn{3}{c}{\textbf{Bottom 20\% ($P(s,o) \le Q_{20}$)}} \\"
        ),
        r"\cmidrule(lr){2-4} \cmidrule(lr){5-7}",
        (
            r"\textbf{Model} & \textbf{$R^2$: CO-OCCUR} & \textbf{$R^2$: SMI} "
            r"& \textbf{$P(s,o)$ Range} & \textbf{$R^2$: CO-OCCUR} & \textbf{$R^2$: SMI} "
            r"& \textbf{$P(s,o)$ Range} \\"
        ),
    ]

    prev_fam = None
    for row in rows:
        if row["family"] != prev_fam:
            lines.append(r"\midrule")
            lines.append(rf"\multicolumn{{7}}{{l}}{{\textbf{{{row['family']}}}}} \\")
            prev_fam = row["family"]
        dag = r"\rlap{$^\dagger$}" if row["bottom20_cooccur_bins"] <= 3 else ""
        disp = display_model_name(row["model"])
        lines.append(
            f"{disp:<14} & {row['top20_r2_cooccur']:.3f} & {row['top20_r2_smi']:.3f} "
            f"& {row['top20_p_range']} & {row['bottom20_r2_cooccur']:.3f}{dag} "
            f"& {row['bottom20_r2_smi']:.3f} & {row['bottom20_p_range']} \\\\"
        )

    mean_top_co = np.mean([r["top20_r2_cooccur"] for r in rows])
    mean_top_smi = np.mean([r["top20_r2_smi"] for r in rows])
    mean_bot_co = np.mean([r["bottom20_r2_cooccur"] for r in rows])
    mean_bot_smi = np.mean([r["bottom20_r2_smi"] for r in rows])
    lines.extend([
        r"\midrule",
        (
            rf"\textbf{{Mean ({len(rows)} models)}} & {mean_top_co:.3f} & {mean_top_smi:.3f} "
            rf"& -- & {mean_bot_co:.3f}\rlap{{$^{{\dagger}}$}} & {mean_bot_smi:.3f} & -- \\"
        ),
        r"\bottomrule",
        r"\end{tabular}",
        r"}",
        rf"\end{{{env}}}",
    ])
    return "\n".join(lines) + "\n"


def print_summary(rows: List[dict]) -> None:
    header = (
        f"{'Model':<15} | {'Top20 CO':>8} {'Top20 SMI':>9} {'Top20 P(s,o) Range':>21} | "
        f"{'Bot20 CO':>9} {'Bot20 SMI':>9} {'Bot20 P(s,o) Range':>21} | {'BotBins(CO/SMI)':>15}"
    )
    print(header)
    print("-" * len(header))
    for r in rows:
        dag = "*" if r["bottom20_cooccur_bins"] <= 3 else " "
        disp = display_model_name(r["model"])
        print(
            f"{disp:<15} | {r['top20_r2_cooccur']:8.3f} {r['top20_r2_smi']:9.3f} "
            f"{r['top20_p_range']:>21} | {r['bottom20_r2_cooccur']:8.3f}{dag} "
            f"{r['bottom20_r2_smi']:9.3f} {r['bottom20_p_range']:>21} | "
            f"{r['bottom20_cooccur_bins']:>7d} / {r['bottom20_smi_bins']:<5d}"
        )
    print("-" * len(header))
    mean_top_co = float(np.mean([r["top20_r2_cooccur"] for r in rows]))
    mean_top_smi = float(np.mean([r["top20_r2_smi"] for r in rows]))
    mean_bot_co = float(np.mean([r["bottom20_r2_cooccur"] for r in rows]))
    mean_bot_smi = float(np.mean([r["bottom20_r2_smi"] for r in rows]))
    print(
        f"{'Mean (24)':<15} | {mean_top_co:8.3f} {mean_top_smi:9.3f} {'--':>21} | "
        f"{mean_bot_co:8.3f}* {mean_bot_smi:9.3f} {'--':>21} |"
    )

    non_roots = [r for r in rows if r["bottom20_cooccur_bins"] > 3]
    nr_bot_co = float(np.mean([r["bottom20_r2_cooccur"] for r in non_roots]))
    nr_bot_smi = float(np.mean([r["bottom20_r2_smi"] for r in non_roots]))
    nr_wins = sum(r["bottom20_r2_smi"] > r["bottom20_r2_cooccur"] for r in non_roots)
    print(
        f"{f'Non-ROOTS ({len(non_roots)})':<15} | {'--':>8} {'--':>9} {'--':>21} | "
        f"{nr_bot_co:8.3f}  {nr_bot_smi:9.3f} {'--':>21} | SMI > CO: {nr_wins}/{len(non_roots)}"
    )
    print("* ROOTS (BLOOM) Bottom 20% has only integer co-occurrence counts {1, 2, 3} -> 3 CO-OCCUR bins (1 residual DoF).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce revised Table 2 (Top 20% & Bottom 20% frequency stratification).")
    parser.add_argument("--baseline", type=Path, default=REPO_ROOT / "download_tools/baseline.xlsx")
    parser.add_argument("--merge-dir", type=Path, default=REPO_ROOT / "infer/merge_outputs")
    parser.add_argument("--csv", type=Path, default=None, help="Optional path to save full numeric CSV.")
    parser.add_argument("--latex", type=Path, default=None, help="Optional path to save LaTeX table.")
    parser.add_argument("--single-column", action="store_true", help="Emit single-column `table` instead of `table*`.")
    args = parser.parse_args()

    df = pd.read_excel(args.baseline)
    rows: List[dict] = []
    for _, rec in df.iterrows():
        model = str(rec["models"]).split("/")[-1]
        model_size_b = float(rec["model_size"])
        data_path = args.merge_dir / f"{model}.json"
        rows.append(evaluate_model(data_path, model, model_size_b))

    print_summary(rows)

    if args.csv is not None:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nSaved CSV to {args.csv}")

    if args.latex is not None:
        args.latex.parent.mkdir(parents=True, exist_ok=True)
        args.latex.write_text(render_latex(rows, double_column=not args.single_column), encoding="utf-8")
        print(f"Saved LaTeX to {args.latex}")


if __name__ == "__main__":
    main()
