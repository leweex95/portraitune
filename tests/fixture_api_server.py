"""Loopback API server with deterministic in-process fixtures for browser tests."""

import os
import tempfile
from decimal import Decimal
from http.server import ThreadingHTTPServer
from pathlib import Path

from portraitune.config import Settings
from portraitune.engine import ExecutionEngine
from portraitune.local_api import LocalApi, _handler
from portraitune.optimization import OptimizationService
from tests.test_optimization import FixtureGateway, FixtureIdentity


def main() -> None:
    port = int(os.environ.get("PORTRAITUNE_FIXTURE_PORT", "8765"))
    with tempfile.TemporaryDirectory(prefix="portraitune-web-fixture-") as root:
        settings = Settings(
            data_dir=Path(root),
            allow_paid_inference=False,
            max_spend_usd=Decimal("0"),
            request_cost_reserve_usd=Decimal("0"),
            max_inferences=20,
            max_generations=20,
            max_concurrency=1,
            timeout_seconds=2,
            max_retries=0,
        )
        engine = ExecutionEngine(settings)
        gateway = FixtureGateway()
        gateway.engine = engine
        service = OptimizationService(
            engine, gateway=gateway, identity=FixtureIdentity()
        )
        api = LocalApi(engine, service=service, async_optimizations=False)
        server = ThreadingHTTPServer(("127.0.0.1", port), _handler(api))
        server.daemon_threads = True
        try:
            print(
                f"Fixture API listening on http://127.0.0.1:{port}/api/v1",
                flush=True,
            )
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            api.close()


if __name__ == "__main__":
    main()
