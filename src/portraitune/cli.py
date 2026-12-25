"""Minimal safe operational CLI."""

import argparse
import json
import sys
from pathlib import Path

from .config import ensure_private_root, load_settings
from .engine import (
    ExecutionEngine,
    ExecutionFailure,
    ExecutionRequest,
    PaidInferenceBlocked,
)
from .execution_store import ExecutionStore
from .providers import capabilities_for


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="portraitune")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="validate local runtime configuration")
    config.add_subparsers(dest="config_command", required=True).add_parser("validate")
    commands.add_parser("providers", help="inspect declared provider capabilities")
    ingest = commands.add_parser("ingest", help="privately ingest 10 to 20 photographs")
    ingest.add_argument("photos", nargs="+", type=Path)
    execute = commands.add_parser("execute", help="run a provider operation")
    execute.add_argument("--request-file", type=Path)
    execute.add_argument("--operation", choices=("analyze", "edit"))
    execute.add_argument("--provider", choices=("openai", "gemini"))
    execute.add_argument("--model")
    execute.add_argument("--artifact", action="append", default=[])
    execute.add_argument("--prompt-file", type=Path)
    execute.add_argument("--prompt-version")
    execute.add_argument("--independent", action="store_true")
    executions = commands.add_parser("executions", help="inspect or resume executions")
    execution_commands = executions.add_subparsers(dest="execution_command", required=True)
    execution_commands.add_parser("list")
    show = execution_commands.add_parser("show")
    show.add_argument("execution_id")
    resume = execution_commands.add_parser("resume")
    resume.add_argument("execution_id")
    commands.add_parser("cleanup", help="expire derived artifacts per retention policy")
    serve = commands.add_parser("serve", help="serve the loopback-only local application API")
    serve.add_argument("--port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
        if args.command == "config":
            root = ensure_private_root(settings)
            print(f"Private data root: {root}")
            print(f"Paid inference: {'enabled' if settings.allow_paid_inference else 'disabled'}")
            print(f"Run limits: {settings.max_inferences} inferences, "
                  f"{settings.max_generations} generations, ${settings.max_spend_usd} USD")
            return 0
        if args.command == "providers":
            _print_capabilities()
            return 0
        engine = ExecutionEngine(settings)
        if args.command == "serve":
            from .local_api import serve_local

            serve_local(engine, args.port)
            return 0
        if args.command == "ingest":
            records = engine.artifacts.ingest(args.photos)
            print(json.dumps([
                {"artifact_id": item.artifact_id, "sha256": item.sha256}
                for item in records
            ], indent=2))
            return 0
        if args.command == "execute":
            request = _request_from_args(args, engine)
            execution_id, status = engine.execute(request)
            print(json.dumps({"execution_id": execution_id, "status": status}))
            return 0 if status == "completed" else 1
        if args.command == "executions":
            store = ExecutionStore(engine.database)
            if args.execution_command == "list":
                print(json.dumps(store.list(), indent=2))
            elif args.execution_command == "show":
                _show_execution(store, args.execution_id)
            else:
                status = engine.resume(args.execution_id)
                print(json.dumps({"execution_id": args.execution_id, "status": status}))
            return 0
        if args.command == "cleanup":
            removed = engine.artifacts.cleanup()
            print(f"Expired derived artifacts: {removed}")
            return 0
    except Exception as exc:
        if isinstance(exc, ExecutionFailure):
            print(f"portraitune: execution stopped ({exc.code})", file=sys.stderr)
        elif isinstance(exc, PaidInferenceBlocked):
            print("portraitune: paid inference is disabled or lacks configured limits", file=sys.stderr)
        else:
            code = getattr(exc, "code", None)
            if code:
                print(f"portraitune: operation blocked ({code})", file=sys.stderr)
            else:
                print(f"portraitune: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 2


def _request_from_args(args, engine: ExecutionEngine) -> ExecutionRequest:
    if args.request_file:
        return engine.validate_request_file(args.request_file)
    if not all((args.operation, args.provider, args.model, args.prompt_file,
                args.prompt_version, args.artifact)):
        raise ValueError("use --request-file or provide operation, model, artifacts, and prompt file")
    prompt_path = args.prompt_file.expanduser().resolve()
    if not _is_inside(engine.root, prompt_path):
        raise ValueError("prompt file must be inside private data storage")
    if prompt_path.stat().st_size > 80_000:
        raise ValueError("prompt file exceeds the 20,000 character limit")
    prompt = prompt_path.read_text(encoding="utf-8")
    return ExecutionRequest(
        operation=args.operation,
        provider=args.provider,
        model=args.model,
        artifact_ids=args.artifact,
        prompt=prompt,
        prompt_version=args.prompt_version,
        independent=args.independent,
        max_inferences=engine.settings.max_inferences,
        max_generations=engine.settings.max_generations,
        max_cost_usd=engine.settings.max_spend_usd,
        request_cost_reserve_usd=engine.settings.request_cost_reserve_usd,
    )


def _show_execution(store: ExecutionStore, execution_id: str) -> None:
    execution = store.get(execution_id)
    tasks = store.tasks(execution_id)
    print(json.dumps({
        "execution_id": execution_id,
        "status": execution["status"],
        "operation": execution["operation"],
        "provider": execution["provider"],
        "requested_model": execution["requested_model"],
        "tasks": [
            {"task_id": task["task_id"], "state": task["state"],
             "cache_hit": bool(task["cache_hit"]), "error_code": task["error_code"]}
            for task in tasks
        ],
        "provenance": store.provenance(execution_id),
    }, indent=2))


def _print_capabilities() -> None:
    records = [
        capability.model_dump(mode="json")
        for provider in ("openai", "gemini")
        for capability in capabilities_for(provider)
    ]
    print(json.dumps(records, indent=2))


def _is_inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
