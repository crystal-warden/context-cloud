"""The model audit's one connection: an OpenAI compatible chat completions endpoint (model_audit.py).

Kept apart from model_audit.py, whose verdict reading and display the index imports wherever contests are shown, so that
nothing a pack ships opens a connection unless this module is imported, which only the audit command and the MCP tool
do, and only when a model is configured.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

from contextcloud.model_audit import (ENV_ENDPOINT, ENV_KEY, ENV_MODEL, ENV_TIMEOUT, MAX_TOKENS, Unavailable,
                                      engine_name)


def configured(endpoint: Optional[str] = None, model: Optional[str] = None) -> Optional["ModelClient"]:
    """The client the arguments or the environment ask for, or None (off): an endpoint and a model name are both
    needed; `0`, `off`, `none` or `false` as the endpoint turns it off."""
    endpoint = endpoint if endpoint is not None else os.environ.get(ENV_ENDPOINT, "")
    model = model if model is not None else os.environ.get(ENV_MODEL, "")
    if not endpoint or endpoint.strip().lower() in ("0", "off", "none", "false") or not model:
        return None
    try:
        timeout = float(os.environ.get(ENV_TIMEOUT, 300))
    except ValueError:
        timeout = 300.0
    return ModelClient(endpoint.strip(), model.strip(), os.environ.get(ENV_KEY) or None, timeout)


class ModelClient:
    """One OpenAI compatible chat completions endpoint. Requests go to it alone: no proxy from the environment, no
    redirect followed to another host, no retry."""

    def __init__(self, endpoint: str, model: str, key: Optional[str] = None, timeout: float = 300.0) -> None:
        parsed = urllib.parse.urlparse(endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"the model endpoint must be an http or https URL, not {endpoint!r}")
        base = endpoint.rstrip("/")
        self.url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        self.endpoint = endpoint
        self.model = model
        self.engine = engine_name(model)
        self.key = key
        self.timeout = timeout

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def ask(self, messages: List[Dict], max_tokens: int = MAX_TOKENS) -> Tuple[str, Dict]:
        """The completion's text and token counts, or Unavailable."""
        body = json.dumps({"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                           "messages": messages}).encode()
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise Unavailable(f"the model endpoint answered HTTP {error.code}")
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise Unavailable(f"the model endpoint at {self.url} could not be reached: "
                              f"{getattr(error, 'reason', None) or error}")
        except ValueError:
            raise Unavailable("the model endpoint's reply was not JSON")
        try:
            text = reply["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise Unavailable("the model endpoint's reply had no completion")
        return text or "", reply.get("usage") or {}
