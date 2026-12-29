"""Shared request lifecycle for the two investment research screens."""
from dataclasses import dataclass, field
from datetime import datetime

from textual.screen import ModalScreen
from textual.widgets import Input, Static


@dataclass(frozen=True, slots=True)
class Query:
    tab: str
    raw: str
    kind: str
    started: datetime = field(default_factory=datetime.now)


class ResearchHub(ModalScreen):
    request: Query | None = None

    def _set_status(self, text, error=False):
        status = self.query_one("#status", Static)
        status.update(text)
        status.set_class(error, "error")

    def _invalidate(self):
        self.request = None
        self.busy = False
        self._clear_result()
        self._sync_controls()

    def on_input_changed(self, event: Input.Changed):
        if self.closing or not self.is_mounted or self.request is None:
            return
        if event.input.value.strip() != self.request.raw:
            self._invalidate()
            self._set_status("查询内容已变更，按 Enter 查询。")

    def _begin(self, kind, message, *, busy=True):
        self.request = Query(self.tab, self.query_one("#query", Input).value.strip(), kind)
        self.busy = busy
        self._sync_controls()
        self._set_status(message)
        return self.request

    def _accept(self, request):
        # Identity distinguishes even two consecutive requests with identical inputs.
        return (not self.closing and self.is_mounted and self.request is request
                and self.tab == request.tab and self.query_one("#query", Input).value.strip() == request.raw)

    def _done(self, message, error=False):
        self.busy = False
        self._sync_controls()
        self._set_status(f"{self.request.started:%H:%M:%S}  {message}", error)
