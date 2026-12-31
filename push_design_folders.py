"""Push each top-level site design folder in a separate GitHub push."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import PurePosixPath

GIB = 1024**3
DEFAULT_LIMIT = int(1.8 * GIB)


def git(*args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def tracked_paths(revision: str) -> list[str]:
    raw = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "-z", revision],
        check=True,
        capture_output=True,
    ).stdout
    return [path.decode() for path in raw.split(b"\0") if path]


def tracked_sizes(revision: str) -> dict[str, int]:
    raw = subprocess.run(
        ["git", "ls-tree", "-r", "-l", "-z", revision],
        check=True,
        capture_output=True,
    ).stdout
    sizes: dict[str, int] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        metadata, path = record.split(b"\t", 1)
        fields = metadata.split()
        if fields[1] == b"blob" and fields[3] != b"-":
            sizes[path.decode()] = int(fields[3])
    return sizes


def site_folder(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if len(parts) >= 3 and parts[0] == "site":
        return "/".join(parts[:2])
    return None


def folder_plan(
    source: str, base: str, max_bytes: int
) -> tuple[list[tuple[str, list[str], int]], list[str], int]:
    source_paths = tracked_paths(source)
    base_paths = tracked_paths(base)
    all_paths = source_paths + base_paths
    folders = sorted({folder for path in all_paths if (folder := site_folder(path))})
    other_paths = sorted(
        {path for path in all_paths if site_folder(path) is None}
    )
    source_sizes = tracked_sizes(source)
    other_size = 0
    folder_sizes: dict[str, int] = {}
    direct_files: dict[str, list[str]] = {}
    children: dict[str, set[str]] = {}

    for path, size in source_sizes.items():
        folder = site_folder(path)
        if folder is None:
            other_size += size
        else:
            parts = PurePosixPath(path).parts
            for depth in range(2, len(parts)):
                directory = "/".join(parts[:depth])
                folder_sizes[directory] = folder_sizes.get(directory, 0) + size
            parent = "/".join(parts[:-1])
            direct_files.setdefault(parent, []).append(path)

    for path in all_paths:
        parts = PurePosixPath(path).parts
        if site_folder(path) is None:
            continue
        for depth in range(2, len(parts) - 1):
            parent = "/".join(parts[:depth])
            child = "/".join(parts[: depth + 1])
            children.setdefault(parent, set()).add(child)

    def split_oversized(folder: str) -> list[tuple[str, list[str], int]]:
        size = folder_sizes.get(folder, 0)
        if size <= max_bytes:
            return [(folder, [folder], size)]

        batches: list[tuple[str, list[str], int]] = []
        files = sorted(direct_files.get(folder, []))
        chunks: list[tuple[list[str], int]] = []
        chunk_paths: list[str] = []
        chunk_size = 0
        for path in files:
            file_size = source_sizes.get(path, 0)
            if file_size > max_bytes:
                raise RuntimeError(
                    f"{path} is {file_size / GIB:.2f} GiB, above the "
                    f"{max_bytes / GIB:.2f} GiB per-push limit."
                )
            if chunk_paths and chunk_size + file_size > max_bytes:
                chunks.append((chunk_paths, chunk_size))
                chunk_paths, chunk_size = [], 0
            chunk_paths.append(path)
            chunk_size += file_size
        if chunk_paths:
            chunks.append((chunk_paths, chunk_size))
        for index, (paths, chunk_bytes) in enumerate(chunks, start=1):
            label = f"{folder} files {index}/{len(chunks)}" if len(chunks) > 1 else f"{folder} files"
            batches.append((label, paths, chunk_bytes))

        for child in sorted(children.get(folder, set())):
            batches.extend(split_oversized(child))

        if not batches:
            raise RuntimeError(f"Cannot split oversized folder {folder} into smaller pushes.")
        return batches

    batches = [batch for folder in folders for batch in split_oversized(folder)]
    return batches, other_paths, other_size


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Push each direct child of site/ in a separate Git push."
    )
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", help="Target branch; defaults to the checked-out branch")
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_LIMIT,
        help="Conservative raw-content limit for each push (default: 1.8 GiB)",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually create and push commits; without this flag, only print the plan",
    )
    args = parser.parse_args()

    try:
        if git("status", "--porcelain", "--untracked-files=all"):
            raise RuntimeError("Working tree must be clean; commit or stash changes first.")

        branch = args.branch or git("branch", "--show-current")
        if not branch:
            raise RuntimeError("Check out a branch before running this script.")

        if args.execute:
            git("fetch", args.remote, branch)

        base_ref = f"refs/remotes/{args.remote}/{branch}"
        base = git("rev-parse", "--verify", base_ref, check=False)
        if not base:
            raise RuntimeError(f"Remote-tracking branch {args.remote}/{branch} was not found.")
        source = git("rev-parse", "HEAD")
        local_ref = git("symbolic-ref", "-q", "HEAD", check=False)
        if args.execute and local_ref != f"refs/heads/{branch}":
            raise RuntimeError(f"Check out the target branch {branch!r} before executing.")

        if args.max_bytes <= 0:
            raise RuntimeError("--max-bytes must be greater than zero.")

        groups, other_paths, other_size = folder_plan(source, base, args.max_bytes)
        if other_size > args.max_bytes:
            raise RuntimeError(
                f"Repository metadata is {other_size / GIB:.2f} GiB, "
                f"above the {args.max_bytes / GIB:.2f} GiB limit."
            )

        print(f"Source commit: {source[:12]}")
        print(f"Starting remote commit: {base[:12]}")
        print(f"Site folder pushes: {len(groups)}")
        print(f"Other repository files: {len(other_paths)} (one metadata push)")
        print(f"Metadata size: {other_size / GIB:.3f} GiB")
        print(f"Largest site batch: {max((size for _, _, size in groups), default=0) / GIB:.3f} GiB")
        if not args.execute:
            print("Dry run only. Review the plan, then add --execute to push.")
            return 0

        current = base
        index_file = os.path.abspath(f".git/push-design-index-{os.getpid()}")
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = index_file
        try:
            git("read-tree", current, env=env)
            push_groups = [("repository metadata", other_paths)] + [
                (label, paths) for label, paths, _ in groups
            ]
            for label, paths in push_groups:
                if not paths:
                    continue
                before = git("write-tree", env=env)
                git("add", "-A", "--", *paths, env=env)
                tree = git("write-tree", env=env)
                if tree == before:
                    continue
                commit = git(
                    "commit-tree",
                    tree,
                    "-p",
                    current,
                    "-m",
                    f"Add {label}",
                    env=env,
                )
                git("push", args.remote, f"{commit}:refs/heads/{branch}")
                current = commit
                print(f"Pushed {label}: {commit[:12]}")
        finally:
            try:
                os.remove(index_file)
            except FileNotFoundError:
                pass

        if current != base:
            old_head = git("rev-parse", "HEAD")
            backup = f"backup/pre-folder-push-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            git("branch", backup, old_head)
            git("update-ref", f"refs/heads/{branch}", current, old_head)
            git("update-ref", base_ref, current)
            print(f"Local branch updated; original history retained as {backup}.")
        print("All folder pushes completed.")
        return 0
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())