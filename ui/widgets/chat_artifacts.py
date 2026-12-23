"""Uyumluluk köprüsü — modüler sohbet kartları artık ui/widgets/chat/ paketi altındadır."""
from ui.widgets.chat import (  # noqa: F401
    DESTRUCTIVE_KEYWORDS,
    parse_paint_commands,
    split_unfenced_paint_segments,
    PythonExecWorker,
    PipInstallWorker,
    CodeBlockCard,
    InlineSvgCard,
    InlinePaintCanvas,
    InlineMermaidCard,
    InlineTableCard,
    InlineDiffCard,
    InlineMathCard,
    StudioBridgeCard,
    InlineTerminalCard,
    ThinkingCard,
    UserTurnWidget,
    AssistantTurnWidget,
)
from ui.widgets.chat.paint_canvas import _PaintSurface  # noqa: F401
