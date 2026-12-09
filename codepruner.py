"""Offline cleanup trials for C and C++ projects."""
import argparse
import csv
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path


def run(args, cwd, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, **kwargs)


def output(args, cwd):
    return run(args, cwd, stdout=subprocess.PIPE).stdout


def local(root, name):
    path = (root / name).resolve()
    path.relative_to(root)
    return path


def analyze(tree, config):
    """Intersect compiler findings across every configured compilation database."""
    variants = []
    for database in config["databases"]:
        seen = {}
        entries = json.loads(local(tree, database).read_text())
        for entry in entries:
            directory = Path(entry["directory"])
            if not directory.is_absolute():
                directory = tree / directory
            directory = directory.resolve()
            directory.relative_to(tree)
            source = (directory / entry["file"]).resolve()
            if not any(source.is_relative_to(local(tree, d)) for d in config["cleanup_dirs"]):
                continue
            args = entry.get("arguments") or shlex.split(entry["command"])
            # Accept simple GCC compile commands. Redirect object output and omit dependency files.
            cleaned = []
            it = iter(args)
            for arg in it:
                if arg in ("-o", "-MF", "-MT", "-MQ"):
                    next(it)
                elif arg not in ("-MD", "-MMD", "-MP"):
                    cleaned.append(arg)
            if "-c" not in cleaned:
                raise ValueError("Expected a GCC compile command with -c")
            with tempfile.TemporaryDirectory() as tmp:
                result = run(cleaned + ["-Wunused-function", "-Wno-error=unused-function",
                             "-fdiagnostics-format=json", "-o", str(Path(tmp)/"check.o")],
                             directory, stderr=subprocess.PIPE)
            hits = set()
            for item in json.loads(result.stderr):
                if item.get("option") != "-Wunused-function":
                    continue
                caret = item["locations"][0]["caret"]
                if (directory / caret["file"]).resolve() == source:
                    hits.add(caret["line"])
            key = source.relative_to(tree).as_posix()
            seen[key] = hits if key not in seen else seen[key] & hits
        variants.append({(file, line) for file, lines in seen.items() for line in lines})
    if not variants:
        raise ValueError("Configure at least one compilation database")
    return sorted(set.intersection(*variants))


def reports(tree, cfg, out):
    rows = analyze(tree, cfg)
    with (out/"candidates.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["source", "line", "diagnostic"])
        writer.writerows((f, n, "-Wunused-function") for f, n in rows)
    return rows


def build(tree, cfg):
    for group in ("configure", "build", "test"):
        if not cfg[group]:
            raise ValueError(f"Configure at least one {group} command")
        for command in cfg[group]:
            run(command, tree)
    hashes = {}
    for name in cfg["artifacts"]:
        path = local(tree, name)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or empty artifact: {name}")
        with path.open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if not hashes:
        raise ValueError("Configure at least one artifact")
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["analyze", "trial"])
    parser.add_argument("--config", type=Path, default=Path("codepruner.json"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--base", default="HEAD")
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument("--patch", type=Path, help="Validate a reviewed Git patch against the selected commit")
    changes.add_argument("--symbol", help="One reviewed source:line from candidates.csv")
    args = parser.parse_args()
    root = Path(output(["git", "rev-parse", "--show-toplevel"], Path.cwd()).decode().strip())
    cfg = json.loads(args.config.read_text())
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if args.action == "analyze":
        reports(root, cfg, out)
        return 0
    if not args.symbol and not args.patch:
        raise ValueError("A trial requires a symbol or a reviewed patch")
    if args.patch:
        patch = args.patch.resolve()
    else:
        name, number = args.symbol.rsplit(":", 1)
        line = int(number)
    commit = output(["git", "rev-parse", "--verify", args.base+"^{commit}"], root).decode().strip()
    record = {"commit": commit, "candidate": args.symbol or args.patch.name, "hashes": {}, "status": "incomplete"}
    try:
        # Reuse the same absolute path to avoid differences in embedded debug paths.
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)/"source"
            for stage in ("baseline", "repeat", "trial"):
                run(["git", "worktree", "add", "--detach", str(tree), commit], root)
                try:
                    if any(local(tree, p).exists() for p in cfg["artifacts"]):
                        raise ValueError("Build artifacts must be fresh outputs")
                    if stage == "trial" and args.patch:
                        run(["git", "apply", "--check", str(patch)], tree)
                        run(["git", "apply", str(patch)], tree)
                        (out/"candidate.patch").write_bytes(patch.read_bytes())
                    elif stage == "trial":
                        for command in cfg["configure"]:
                            run(command, tree)
                        if (name, line) not in reports(tree, cfg, out):
                            raise ValueError("Compiler evidence missing from fresh databases")
                        path = local(tree, name)
                        run(["git", "ls-files", "--error-unmatch", "--", name], tree)
                        lines = path.read_bytes().splitlines(keepends=True)
                        # Deliberately narrow grammar for a complete standalone definition.
                        pattern = rb"static[ \t]+(?:int|long|unsigned|bool)[ \t]+\w+\((?:void)?\)[ \t]*\{[ \t]*return[ \t]+(?:[0-9]+|true|false);[ \t]*\}"
                        if not re.fullmatch(pattern, lines[line-1].strip()):
                            raise ValueError("Report only: unsupported source form")
                        if line > 1 and lines[line-2].rstrip().endswith(b"\\"):
                            raise ValueError("Report only: continued line")
                        del lines[line-1]
                        path.write_bytes(b"".join(lines))
                        (out/"candidate.patch").write_bytes(output(["git","diff","--",name],tree))
                    record["hashes"][stage] = build(tree, cfg)
                    if stage == "repeat" and record["hashes"][stage] != record["hashes"]["baseline"]:
                        record["status"] = "baseline_not_reproducible"
                        return 2
                finally:
                    run(["git","worktree","remove","--force",str(tree)],root)
        same = record["hashes"]["baseline"] == record["hashes"]["trial"]
        record["status"] = "ready_for_review" if same else "artifact_difference"
        return 0 if same else 2
    finally:
        (out/"result.json").write_text(json.dumps(record, indent=2)+"\n")


def cli():
    try:
        return main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        if getattr(error, "stderr", None):
            print(error.stderr.decode(errors="replace"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
