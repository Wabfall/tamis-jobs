"""Add `user_id=<value>` to the named calls, where it is missing.

Usage: python -m scripts.add_user_id_kwarg --names a,b,c tests

Serves the multi-user work: when a `Database` method requires a `user_id`,
all its calls in the tests receive account #1's. A call that already carries
`user_id=` is not touched, so running the script again changes nothing.

The filter is on the called name (attribute or function), not on the object's
type: `x.get_feedback()` is rewritten even if `x` is not a `Database`. It is
an accepted simplification -- see task 8's report for the audit checking that
it causes no problem on the names actually passed by tasks 9 to 12.
"""
import argparse
import ast
import io
import sys
import tokenize
from pathlib import Path

# Tokens to ignore when looking for the last significant element before the
# closing parenthesis: a comment or an implicit line break (inside the
# parentheses) do not count as an "argument".
_SKIPPED_TOKENS = (tokenize.COMMENT, tokenize.NL)


def _called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def rewrite(source: str, names: set[str], value: str = "1",
            counts: dict[str, int] | None = None) -> str:
    data = source.encode("utf-8")
    data_lines = data.splitlines(keepends=True)
    line_starts = [0]
    for line in data_lines:
        line_starts.append(line_starts[-1] + len(line))

    # `ast` reports columns in UTF-8 bytes, even when given a string (not
    # only bytes) -- otherwise an "é" earlier on the line would shift the
    # insertion. `tokenize` counts in characters. A single tree (in bytes) is
    # enough for everything: its position is converted per line, by decoding
    # the prefix of the line concerned, to find the same ')' token in the
    # `tokenize` stream.
    tree = ast.parse(data)
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    token_index_by_start = {tok.start: i for i, tok in enumerate(tokens)}

    edits: list[tuple[int, bytes]] = []
    for node in _calls(tree):
        name = _called_name(node)
        if name not in names:
            continue
        if any(keyword.arg == "user_id" for keyword in node.keywords):
            continue

        closing = line_starts[node.end_lineno - 1] + node.end_col_offset - 1
        if data[closing:closing + 1] != b")":
            raise ValueError(f"line {node.lineno}: closing parenthesis not found")

        line_bytes = data_lines[node.end_lineno - 1]
        byte_col_in_line = closing - line_starts[node.end_lineno - 1]
        char_col = len(line_bytes[:byte_col_in_line].decode("utf-8"))
        rparen_start = (node.end_lineno, char_col)
        token_pos = token_index_by_start.get(rparen_start)
        if token_pos is None or tokens[token_pos].string != ")":
            raise ValueError(f"line {node.lineno}: ')' token not found")

        previous_pos = token_pos - 1
        while previous_pos >= 0 and tokens[previous_pos].type in _SKIPPED_TOKENS:
            previous_pos -= 1
        previous = tokens[previous_pos].string if previous_pos >= 0 else ""

        if previous == "(":
            text = f"user_id={value}"
        elif previous == ",":
            text = f" user_id={value}"
        else:
            text = f", user_id={value}"
        edits.append((closing, text.encode("utf-8")))
        if counts is not None:
            counts[name] = counts.get(name, 0) + 1

    # From the end to the start: an insertion only shifts what follows it.
    for position, text in sorted(edits, reverse=True):
        data = data[:position] + text + data[position:]
    result = data.decode("utf-8")
    ast.parse(result)          # a badly rewritten call must fail here, not in CI
    return result


def _python_files(paths: list[str]):
    for name in paths:
        path = Path(name)
        if path.is_dir():
            yield from sorted(path.rglob("*.py"))
        else:
            yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--names", required=True,
                        help="method or function names, comma-separated")
    parser.add_argument("--value", default="1")
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    names = {n.strip() for n in args.names.split(",") if n.strip()}
    counts = {n: 0 for n in names}
    modified_files = 0
    for path in _python_files(args.paths):
        try:
            before = path.read_bytes().decode("utf-8")
            after = rewrite(before, names, args.value, counts=counts)
        except (SyntaxError, UnicodeDecodeError, ValueError) as error:
            # No atomicity: the files already announced by "modified:" are
            # indeed rewritten; `git checkout -- <folder>` undoes everything
            # if the faulty file must first be fixed by hand.
            raise SystemExit(f"{path}: {error}") from error
        if after != before:
            path.write_bytes(after.encode("utf-8"))
            modified_files += 1
            print(f"modified: {path}")

    total = sum(counts.values())
    print(f"{total} call(s) rewritten in {modified_files} file(s)")
    for name in sorted(n for n, c in counts.items() if c == 0):
        print(f"warning: no call to {name!r} found -- misspelt name?")
    return 0


if __name__ == "__main__":
    sys.exit(main())
