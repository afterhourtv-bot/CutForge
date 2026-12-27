"""Optional stdio transport. MCP clients cannot set or change the project root."""
import json
from pathlib import Path

from .commands import _FIELDS, execute


def build(root: Path):
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ImageContent, TextContent
    except ImportError as exc:
        raise ValueError("Install the optional mcp extra with pip install '.[mcp]'") from exc
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected a local project directory")
    server = FastMCP("CutForge")
    signature = "\n".join(f"{name} {required} [{optional}]" for name, (required, optional) in _FIELDS.items())
    description = (
        'Run one local edit command as data, for example {"command":"list"}. '
        'Paths are relative. Use new output names. Frames start at zero. '
        'Use [left, top, width, height] in pixels for track. '
        'For edit, operations is a list of split, trim, move, remove, duplicate, add, set, '
        'freeze, replace_frame, ripple_delete, insert_gap, configure, transition, roll, ripple, slip, slide, extend_to_playhead, crossfade, track_window, dovi_generate, dovi_extract, dovi_import, dovi_edit, dovi_xml, dovi_inject, dovi_clear, adopt or undo commands. Use dry_run before submit. Read the project with read. '
        'Example: {"command":"edit","project":"edit.json","operations":'
        '[{"op":"split","id":"v1","at":10,"right_id":"v2"}],"out":"v2.json"}. '
        'Use frame or review without out to see PNG images directly. '
        'Command name and required fields with [optional fields]:\n' + signature
    )

    @server.tool(name="cutforge", description=description)
    def run_command(data: dict):
        from .trust import Failure
        try:
            result = execute(root, data)
        except Failure as exc:
            result = {'ok':False,'error':str(exc),'failure':exc.detail}
        image = result.pop("image", None)
        parts = [TextContent(type="text", text=json.dumps(result, allow_nan=False))]
        if image:
            parts.append(ImageContent(type="image", data=image.split(",", 1)[1], mimeType="image/png"))
        return parts

    return server
