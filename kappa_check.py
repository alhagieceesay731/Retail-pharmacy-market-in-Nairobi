"""Compare two labellers, then build the final (gold) labels.

Step 1, after both sheets are done:
    python kappa_check.py labelling/labels_Ala.xlsx labelling/labels_Jonas.xlsx
    -> prints agreement and Cohen's kappa per column
    -> writes labelling/disagreements_for_supervisor.xlsx (one row per listing and column where you differ)

Step 2, after the supervisor has filled the 'supervisor_decision' column:
    python kappa_check.py labelling/labels_Ala.xlsx labelling/labels_Jonas.xlsx --gold
    -> writes labelling/gold_labels.csv
    -> compares the pipeline's answers with the gold labels (labelling/pipeline_answers_sample500.csv)
"""
import re
import sys
from pathlib import Path

import pandas as pd

OUT = Path("labelling")
KEY_COLS = ["brand_tier", "group_id", "reg_id"]          # the brief's 0.8 target applies to these
OTHER_COLS = ["active_ingredient", "form", "strength", "pack_qty", "brand_name"]
TARGET = 0.8


def clean(col, v):
    """Make small spelling differences count as the same answer."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "(blank)"
    s = str(v).strip()
    if s == "":
        return "(blank)"
    if col == "pack_qty":
        try:
            f = float(s)
            return str(int(f)) if f.is_integer() else str(f)
        except ValueError:
            return s.lower()
    if col in ("group_id", "reg_id"):
        return re.sub(r"\s+", "", s).upper()
    s = s.lower()
    if col == "strength":
        s = re.sub(r"\s+", "", s)
    if col == "brand_name":
        s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def read_labels(path):
    df = pd.read_excel(path, sheet_name="Labels", dtype=object)
    df["listing_key"] = df["listing_key"].astype(int)
    return df.set_index("listing_key")


def kappa(a, b):
    """Cohen's kappa for two lists of labels."""
    a, b = pd.Series(a).reset_index(drop=True), pd.Series(b).reset_index(drop=True)
    po = (a == b).mean()
    cats = set(a) | set(b)
    pe = sum((a == c).mean() * (b == c).mean() for c in cats)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe), po


def check_filled(df, who):
    empty = df[KEY_COLS].isna().all(axis=1).sum()
    if empty:
        print(f"Warning: {who} has {empty} rows with tier, group and reg_id all empty.")


def compare(f1, f2):
    a, b = read_labels(f1), read_labels(f2)
    n1, n2 = Path(f1).stem.replace("labels_", ""), Path(f2).stem.replace("labels_", "")
    if list(a.index) != list(b.index):
        sys.exit("The two files do not hold the same listings in the same order. Use the files as created.")
    check_filled(a, n1)
    check_filled(b, n2)

    rows, dis = [], []
    for col in KEY_COLS + OTHER_COLS:
        x = a[col].map(lambda v: clean(col, v))
        y = b[col].map(lambda v: clean(col, v))
        k, po = kappa(x, y)
        rows.append({"column": col, "agreement": round(po, 3), "kappa": round(k, 3),
                     "n_differ": int((x != y).sum()),
                     "meets_0.8": ("yes" if k >= TARGET else "NO") if col in KEY_COLS else ""})
        for key in x.index[x != y]:
            dis.append({"listing_key": key, "row": a.at[key, "row"], "site_id": a.at[key, "site_id"],
                        "title_raw": a.at[key, "title_raw"], "column": col,
                        n1: a.at[key, col], n2: b.at[key, col],
                        f"note_{n1}": a.at[key, "note"], f"note_{n2}": b.at[key, "note"],
                        "supervisor_decision": None})
    summary = pd.DataFrame(rows)
    print(summary.to_string(index=False))
    if (summary.loc[summary.column.isin(KEY_COLS), "kappa"] < TARGET).any():
        print("\nAt least one key column is below 0.8. Look at the disagreements, find the unclear rule, "
              "fix the guide and relabel those rows before sending the file to the supervisor.")

    dis = pd.DataFrame(dis).sort_values(["column", "row"])
    path = OUT / "disagreements_for_supervisor.xlsx"
    with pd.ExcelWriter(path) as w:
        summary.to_excel(w, sheet_name="Summary", index=False)
        dis.to_excel(w, sheet_name="Disagreements", index=False)
    print(f"\n{len(dis)} disagreements written to {path}")


def gold(f1, f2):
    a, b = read_labels(f1), read_labels(f2)
    d = pd.read_excel(OUT / "disagreements_for_supervisor.xlsx", sheet_name="Disagreements", dtype=object)
    d["listing_key"] = d["listing_key"].astype(int)
    missing = d["supervisor_decision"].isna().sum()
    if missing:
        print(f"Warning: {missing} disagreements have no supervisor decision; they stay blank in the gold file.")
    g = a[["row", "site_id", "title_raw"]].copy()
    for col in KEY_COLS + OTHER_COLS:
        x = a[col].map(lambda v: clean(col, v))
        y = b[col].map(lambda v: clean(col, v))
        g[col] = x.where(x == y)
    for r in d.itertuples(index=False):
        if pd.notna(r.supervisor_decision):
            g.at[r.listing_key, r.column] = clean(r.column, r.supervisor_decision)
    g = g.replace("(blank)", "")
    g.reset_index().to_csv(OUT / "gold_labels.csv", index=False, encoding="utf-8-sig")
    print(f"Gold labels written to {OUT / 'gold_labels.csv'}")

    p = pd.read_csv(OUT / "pipeline_answers_sample500.csv", dtype=object)
    p["listing_key"] = p["listing_key"].astype(int)
    p = p.set_index("listing_key").reindex(g.index)
    if "reg_id_notebook" in p:
        p["reg_id"] = p["reg_id"].fillna(p["reg_id_notebook"])
    p["group_id"] = p["group_id"].fillna("NOT_IN_BASKET")
    p["reg_id"] = p["reg_id"].fillna("NOT_FOUND")
    print("\nPipeline vs gold labels (rows with a gold answer only):")
    for col in KEY_COLS + ["active_ingredient", "form", "strength", "pack_qty"]:
        gg = g[col].fillna("")
        ok = gg != ""
        pp = p[col].map(lambda v: clean(col, v)).replace("(blank)", "")
        if col == "group_id":     # the pipeline has no NO_STRENGTH / NEW_STRENGTH codes
            gg = gg.replace({"NO_STRENGTH": "NOT_IN_BASKET", "NEW_STRENGTH": "NOT_IN_BASKET"})
        acc = (gg[ok] == pp[ok]).mean()
        print(f"  {col:18s} correct {acc:6.1%}  (n = {ok.sum()})")


if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    (gold if "--gold" in sys.argv else compare)(*args)
