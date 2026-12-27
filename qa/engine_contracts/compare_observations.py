"""Compare the shared case observations emitted by the isolated contract jobs."""

import argparse
import json
from pathlib import Path


def observations(path, backend, fields):
    results = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if "observed" not in row:
            # Identity, mutation and reference equivalence notices are logged separately.
            continue
        name = row["case"]
        if row["backend"] != backend:
            raise ValueError(f"{path.name}: unexpected backend for {name}")
        if name in results:
            raise ValueError(f"{path.name}: duplicate case {name}")
        results[name] = {field: row[field] for field in fields}
    return results


def compare(cases, reference, double):
    excluded = {name: case["equivalence"] for name, case in cases.items() if "equivalence" in case}
    expected = {"reference": cases.keys() - excluded.keys(), "double": set(cases)}
    for backend, results in (("reference", reference), ("double", double)):
        missing = sorted(expected[backend] - results.keys())
        unexpected = sorted(results.keys() - expected[backend])
        if missing or unexpected:
            raise ValueError(f"{backend}: missing cases {missing}, unexpected cases {unexpected}")
    mismatches = {name: {"reference": reference[name], "double": double[name]}
                  for name in reference if reference[name] != double[name]}
    return {"matched": sorted(reference.keys() - mismatches.keys()),
            "mismatches": mismatches, "double_only": excluded}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=("sqlite", "rhwp"))
    parser.add_argument("reference", type=Path)
    parser.add_argument("double", type=Path)
    args = parser.parse_args()
    spec = json.loads(Path(__file__).with_name(f"{args.engine}-v1.json").read_text(encoding="utf-8"))
    fields = ("observed", "commands") if args.engine == "rhwp" else ("observed",)
    try:
        reference = observations(args.reference, args.engine, fields)
        double = observations(args.double, "double", fields)
        result = compare(spec["cases"], reference, double)
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"engine": args.engine, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"engine": args.engine, **result}, ensure_ascii=False, sort_keys=True))
    return int(bool(result["mismatches"]))


if __name__ == "__main__":
    raise SystemExit(main())
