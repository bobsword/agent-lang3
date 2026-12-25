"""Command-line interface for building, checking and running AL programs."""

import argparse
import sys
import traceback
from pathlib import Path

from .session import Session


def main(argv=None):
    parser = argparse.ArgumentParser(prog="al")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "compile", "run"):
        command = commands.add_parser(action)
        command.add_argument("file", type=Path)
        if action == "compile":
            command.add_argument("-o", "--output", type=Path)
        if action == "run":
            command.add_argument("--retries", type=int, default=0)
            command.add_argument("--context-limit", type=int)
    args = parser.parse_args(argv)
    session = None
    try:
        session = Session.from_env(
            args.file.resolve().parent,
            retries=getattr(args, "retries", 0),
            context_limit=getattr(args, "context_limit", None),
        )
        if args.action == "run":
            session.run_file(args.file)
        else:
            artifact = session.compile_file(args.file)
            if args.action == "check":
                print(f"OK {args.file}")
            else:
                output = args.output or args.file.with_suffix(".py")
                if output.resolve() == args.file.resolve():
                    parser.error("Output would overwrite the AL input")
                code = session.emit(artifact)
                compile(code, str(output), "exec")
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(code, encoding="utf-8")
                print(output)
        return 0
    except SyntaxError as error:
        print("".join(traceback.format_exception_only(error)), file=sys.stderr)
    except Exception as error:
        for frame in traceback.extract_tb(error.__traceback__):
            location = getattr(session, "_locations", {}).get(frame.filename)
            if location:
                print(
                    f"  {frame.filename}:{location.get(frame.lineno, frame.lineno)} in {frame.name}",
                    file=sys.stderr,
                )
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
    return 1
