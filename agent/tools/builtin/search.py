"""Built-in search tools: grep (regex content search) and find_files (glob path search)."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from agent.tools.registry import ToolRegistry
from agent.tools.schema import SideEffect, ToolSpec

# Directories always skipped during search
_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
    ".eggs",
    "*.egg-info",
}

# Max file size (bytes) to attempt reading during grep
_MAX_FILE_SIZE = 2_000_000  # 2 MB


_BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
# Each alternative is a separate walk through the tree.
_MAX_GLOB_ALTERNATIVES = 32


def _expand_braces(pattern: str) -> list[str]:
    """Expand ``{a,b}`` as a shell does: ``*.{ts,tsx}`` gives ``*.ts`` and ``*.tsx``.

    :mod:`pathlib` has no such syntax. Braces without a comma stay literal.
    """
    done: list[str] = []
    todo = [pattern]
    while todo:
        current = todo.pop()
        group = _BRACES.search(current)
        if group is None:
            done.append(current)
            continue
        before, after = current[: group.start()], current[group.end() :]
        todo += [before + part + after for part in group[1].split(",")]
        if len(done) + len(todo) > _MAX_GLOB_ALTERNATIVES:
            raise ValueError(f"Too many {{a,b}} alternatives in glob pattern: {pattern}")
    return done


def _rglob(root: Path, pattern: str) -> list[Path]:
    """Sorted matches of *pattern* below *root*, with ``{a,b}`` support."""
    return sorted({path for p in _expand_braces(pattern) for path in root.rglob(p)})


def _iter_files(root: Path, include_pattern: str = "") -> list[Path]:
    """Walk *root* recursively, skipping hidden/generated dirs and large files.

    When *include_pattern* is given it is treated as a glob matched against
    the path relative to *root* (e.g. ``"**/*.py"`` or ``"src/*.ts"``).
    """
    results: list[Path] = []

    if include_pattern:
        # Use Path.rglob which already handles ** patterns
        for candidate in _rglob(root, include_pattern):
            if not candidate.is_file():
                continue
            rel_parts = candidate.relative_to(root).parts
            if any(part in _SKIP_DIRS or part.startswith(".") for part in rel_parts[:-1]):
                continue
            try:
                if candidate.stat().st_size > _MAX_FILE_SIZE:
                    continue
            except OSError:
                continue
            results.append(candidate)
        return results

    # Full walk — skip directories early for speed
    dirs_to_walk = [root]
    while dirs_to_walk:
        current = dirs_to_walk.pop()
        children = []
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except PermissionError:
            continue
        for child in children:
            if child.is_dir():
                name = child.name
                if name in _SKIP_DIRS or name.startswith("."):
                    continue
                # Also skip dirs matching wildcard patterns in _SKIP_DIRS
                if any(fnmatch.fnmatch(name, pat) for pat in _SKIP_DIRS if "*" in pat):
                    continue
                dirs_to_walk.append(child)
            elif child.is_file():
                try:
                    if child.stat().st_size > _MAX_FILE_SIZE:
                        continue
                except OSError:
                    continue
                results.append(child)

    return sorted(results)


def register_search_tools(registry: ToolRegistry) -> None:
    """Register grep and find_files tools into the given registry."""

    async def grep(
        regex: str,
        include_pattern: str = "",
        case_sensitive: bool = False,
        max_results: int = 50,
        offset: int = 0,
    ) -> str:
        """Search file contents with a regex pattern.

        Returns matching lines with file paths and line numbers.
        Results are capped at *max_results* to prevent context flooding.
        """
        cwd = Path.cwd()
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(regex, flags)
        except re.error as e:
            raise ValueError(f"Invalid regex: {e}")

        files = _iter_files(cwd, include_pattern)
        matches: list[str] = []
        total_matches = 0

        for filepath in files:
            try:
                text = filepath.read_text(encoding="utf-8", errors="replace")
            except (OSError, UnicodeDecodeError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    total_matches += 1
                    if total_matches > offset and len(matches) < max_results:
                        rel = filepath.relative_to(cwd)
                        matches.append(f"{rel}:{lineno}: {line.rstrip()}")

        if not matches:
            return "No matches found."

        header = f"Found {total_matches} match{'es' if total_matches != 1 else ''}"
        if offset > 0:
            header += f" (offset {offset})"
        if total_matches > offset + max_results:
            header += f" (showing {max_results} from position {offset + 1})"
        elif total_matches > max_results:
            header += f" (showing first {max_results})"
        header += ":\n"
        result = header + "\n".join(matches)
        if total_matches <= 10:
            result += "\n\n(Use read_file with start_line/end_line to see context around matches)"
        elif total_matches > offset + max_results:
            result += f"\n\n(Use offset={offset + max_results} to see more results)"
        return result

    async def find_files(
        glob_pattern: str,
        max_results: int = 200,
        offset: int = 0,
    ) -> str:
        """Find files whose paths match a glob pattern.

        Returns paths relative to the working directory, sorted alphabetically.
        Results are capped at *max_results*.
        """
        cwd = Path.cwd()

        raw_matches = _rglob(cwd, glob_pattern)
        files: list[str] = []
        for m in raw_matches:
            if not m.is_file():
                continue
            rel_parts = m.relative_to(cwd).parts
            # Skip hidden/generated directories (but allow hidden files if explicitly matched)
            if any(part in _SKIP_DIRS or part.startswith(".") for part in rel_parts[:-1]):
                continue
            files.append(str(m.relative_to(cwd)))

        total = len(files)
        if total == 0:
            return f"No files matching '{glob_pattern}' found."

        shown = files[offset : offset + max_results]
        header = f"Found {total} file{'s' if total != 1 else ''}"
        if offset > 0:
            header += f" (offset {offset})"
        remaining = total - offset
        if remaining > max_results:
            header += f" (showing {max_results} of {remaining} remaining)"
        elif total > max_results:
            header += f" (showing {len(shown)})"
        header += ":\n"
        result = header + "\n".join(shown)
        if offset + max_results < total:
            result += f"\n\n(Use offset={offset + max_results} to see more results)"
        return result

    # --- Register tools ---

    registry.add(
        ToolSpec(
            name="grep",
            description=(
                "Search file contents using a regex pattern. Returns matching lines with "
                "file paths and line numbers. Use include_pattern to narrow by file type."
            ),
            prompt_snippet="Search file contents with regex",
            prompt_guidelines=[
                (
                    "Use grep to search file contents (symbols, patterns); "
                    "use find_files for path/filename searches."
                ),
                (
                    "Search before assuming a file path, symbol name or project layout; narrow "
                    "large searches with include_pattern (e.g. **/*.py)."
                ),
            ],
            input_schema={
                "type": "object",
                "properties": {
                    "regex": {
                        "type": "string",
                        "description": "Regex pattern to search for (Python re syntax).",
                    },
                    "include_pattern": {
                        "type": "string",
                        "description": (
                            "Optional glob to restrict which files are searched, "
                            "e.g. '**/*.py' or 'src/**/*.{ts,tsx}'. Default: all files."
                        ),
                        "default": "",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": (
                            "Whether the regex match is case-sensitive. Default: false."
                        ),
                        "default": False,
                    },
                    "max_results": {
                        "type": "integer",
                        "description": ("Maximum number of matching lines to return. Default: 50."),
                        "default": 50,
                    },
                    "offset": {
                        "type": "integer",
                        "description": ("Number of matches to skip (for pagination). Default: 0."),
                        "default": 0,
                    },
                },
                "required": ["regex"],
            },
            side_effects=[SideEffect.READ],
            handler=grep,
        )
    )

    registry.add(
        ToolSpec(
            name="find_files",
            description=(
                "Find files by glob pattern. Returns file paths relative to the working "
                "directory. Searches recursively, skipping hidden and generated directories. "
                "Use patterns like '*.py', '**/*.test.js', or 'src/**/*.ts'."
            ),
            prompt_snippet="Find files by glob pattern",
            input_schema={
                "type": "object",
                "properties": {
                    "glob_pattern": {
                        "type": "string",
                        "description": (
                            "Glob pattern to match file paths, e.g. '**/*.py' or '*.{md,txt}'."
                        ),
                    },
                    "max_results": {
                        "type": "integer",
                        "description": ("Maximum number of file paths to return. Default: 200."),
                        "default": 200,
                    },
                    "offset": {
                        "type": "integer",
                        "description": ("Number of files to skip (for pagination). Default: 0."),
                        "default": 0,
                    },
                },
                "required": ["glob_pattern"],
            },
            side_effects=[SideEffect.READ],
            handler=find_files,
        )
    )
