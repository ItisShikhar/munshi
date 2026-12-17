"""Stream Responses over HTTP or reuse a WebSocket for one desktop request."""

import json
from time import monotonic

from openai._models import construct_type
from openai.types.responses import Response
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect


from desktop_agent.application.errors import UserInterruptedPointerMove
from desktop_agent.application.usage_context import check_request_cancelled, run_cancellable_provider_call


class OpenAIResponseError(RuntimeError):
    def __init__(self, code, *, status_code=None, message=None):
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.body = {"code": code, "message": message}


def response_from_event(event):
    """Return the terminal response or raise a provider error."""
    kind = event["type"]
    if kind in {"response.completed", "response.incomplete"}:
        return construct_type(value=event["response"], type_=Response)
    if kind in {"error", "response.failed"}:
        error = event.get("error") or event.get("response", {}).get("error") or event
        raise OpenAIResponseError(
            error.get("code") or kind,
            status_code=event.get("status"),
            message=error.get("message"),
        )
    return None


class HTTPResponses:
    async def _complete_async(self, client, payload):
        async with await client.responses.create(**payload, stream=True) as stream:
            async for event in stream:
                if event.type in {"response.completed", "response.incomplete"}:
                    return event.response, False
                if event.type in {"error", "response.failed"}:
                    response_from_event(event.model_dump(mode="json", by_alias=True))
        raise ConnectionError("OpenAI closed the HTTP stream before completing a response")

    def complete(self, client, payload, *, parent=None, new_items=(), async_client=None):
        if async_client is not None:
            return run_cancellable_provider_call(lambda: self._complete_async(async_client, payload))
        with client.responses.create(**payload, stream=True) as stream:
            for event in stream:
                if event.type in {"response.completed", "response.incomplete"}:
                    return event.response, False
                if event.type in {"error", "response.failed"}:
                    response_from_event(event.model_dump(mode="json", by_alias=True))
        raise ConnectionError("OpenAI closed the HTTP stream before completing a response")


class WebSocketResponses:
    def __init__(self):
        self._socket = None
        self._last_id = None

    def close(self):
        socket, self._socket = self._socket, None
        self._last_id = None
        if socket is not None:
            socket.close()

    def complete(self, client, payload, *, parent=None, new_items=()):
        incremental = parent is not None and parent == self._last_id
        request = (
            {**payload, "previous_response_id": parent, "input": list(new_items)}
            if incremental
            else payload
        )
        try:
            return self._receive(client, request), incremental
        except OpenAIResponseError as error:
            if incremental and error.code == "previous_response_not_found":
                self._last_id = None
                return self._receive(client, payload), False
            if error.code == "websocket_connection_limit_reached":
                self.close()
                return self._receive(client, payload), False
            raise

    def _receive(self, client, payload):
        timeout = client.timeout if isinstance(client.timeout, (int, float)) else 20
        deadline = monotonic() + timeout
        try:
            if self._socket is None:
                headers = {
                    key: value
                    for key, value in {**client.default_headers, **client.auth_headers}.items()
                    if key.lower() in {"authorization", "openai-organization", "openai-project"}
                    and isinstance(value, str)
                }
                self._socket = connect(
                    "wss://api.openai.com/v1/responses",
                    additional_headers=headers,
                    open_timeout=timeout,
                    close_timeout=1,
                )
            self._last_id = None
            self._socket.send(json.dumps({**payload, "type": "response.create"}))
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("OpenAI WebSocket response timed out")
                check_request_cancelled()
                try:
                    message = self._socket.recv(timeout=min(remaining, 0.1))
                except TimeoutError:
                    continue
                response = response_from_event(json.loads(message))
                if response is not None:
                    if response.status == "completed":
                        self._last_id = response.id
                    return response
        except InvalidStatus as error:
            raise OpenAIResponseError(
                "openai_websocket_handshake_failed", status_code=error.response.status_code
            ) from error
        except (ConnectionClosed, OSError) as error:
            self.close()
            if isinstance(error, TimeoutError):
                raise
            raise ConnectionError("OpenAI WebSocket disconnected") from error
        except (UserInterruptedPointerMove, ValueError, TypeError, KeyError):
            self.close()
            raise
