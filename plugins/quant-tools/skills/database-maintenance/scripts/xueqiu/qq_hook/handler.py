"""Start a profile-local bridge on the existing adapter; never create a QQ client."""
import asyncio
import importlib.util
from pathlib import Path
import sys

_lifetime = None


def _bridge_class():
    # The installed hook bundles these two modules; never import an unrelated xueqiu package.
    here = Path(__file__).resolve().parent
    root = here if (here / "qq_gateway.py").is_file() else here.parent
    name = __name__ + "_bridge"
    spec = importlib.util.spec_from_file_location(name, root / "qq_gateway.py", submodule_search_locations=[str(root)])
    if spec is None or spec.loader is None:
        raise ImportError("Missing QQ bridge module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.XueqiuQQGateway


async def handle(event_type, context):
    global _lifetime
    if event_type != "gateway:startup" or "qqbot" not in context.get("platforms", ()):
        return
    if _lifetime is not None and not _lifetime.done():
        return
    from gateway.config import Platform
    from gateway.outbound.senders import _live_adapter
    runner, adapter = _live_adapter(Platform.QQBOT)
    if runner is None or adapter is None:
        raise RuntimeError("No live profile QQ adapter")
    shutdown = runner._shutdown_event
    bridge = _bridge_class()(adapter)
    await bridge.start()

    async def lifetime():
        try:
            await shutdown.wait()
        finally:
            await bridge.close()

    _lifetime = asyncio.create_task(lifetime())