#!/usr/bin/env python3

# BSD 3-Clause License
#
# Copyright (c) 2026 Attila Magyar
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice, this
#    list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
#    this list of conditions and the following disclaimer in the documentation
#    and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its
#    contributors may be used to endorse or promote products derived from
#    this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""
Standalone Python script using only built-in modules to connect to various AI
chatbots. Usable as an interactive CLI application or as a Vim-friendly
stdin/stdout filter.
"""

import argparse
import cmd
import collections.abc
import dataclasses
import datetime
import enum
import hashlib
import http.client
import json
import math
import os
import os.path
import platform
import re
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
import typing
import urllib.parse


is_quiet = False


IS_WINDOWS = platform.system() == "Windows"

HOME_DIR_NAME = os.path.expanduser("~")

STATE_FILE_NAME = os.path.expanduser(
    os.path.join("~", ".ai-cat" if not IS_WINDOWS else "_ai-cat")
)

SYSTEM_PROMPT_FILE_NAME = os.path.expanduser(
    os.path.join("~", ".ai-cat-sys.txt" if not IS_WINDOWS else "_ai-cat-sys.txt")
)

MODELS_CACHE_TTL_SECONDS = 3 * 24 * 60 * 60

EXIT_CODE_ERROR = 2
EXIT_CODE_REPLACE_FAIL = 1


ENV_VAR_NAMES = {
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "google": "GEMINI_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "perplexity": "PERPLEXITY_API_KEY",
    "xai": "XAI_API_KEY",
}

# The winner is the last one which finds a match in a sorted model list.
DEFAULT_MODEL_RE = (
    re.compile(r"^xai/.*$"),
    re.compile(r"^xai/grok.*$"),
    re.compile(r"^xai/grok-[0-9]*$"),
    re.compile(r"^perplexity/sonar.*$"),
    re.compile(r"^perplexity/sonar-pro$"),
    re.compile(r"^perplexity/sonar-reasoning-pro$"),
    re.compile(r"^moonshot/kimi.*$"),
    re.compile(r"^moonshot/kimi.*pro$"),
    re.compile(r"^mistral/mistral-small-latest$"),
    re.compile(r"^mistral/mistral-medium-latest$"),
    re.compile(r"^mistral/mistral-large-latest$"),
    re.compile(r"^deepseek/deepseek.*$"),
    re.compile(r"^deepseek/deepseek-chat$"),
    re.compile(r"^anthropic/claude.*$"),
    re.compile(r"^anthropic/claude-sonnet-[0-9]+(-[0-9]+)?$"),
    re.compile(r"^anthropic/claude-opus-[0-9]+(-[0-9]+)?$"),
    re.compile(r"^google/gemini.*$"),
    re.compile(r"^google/gemini-[0-9.]+(-[a-z_-]+)$"),
    re.compile(r"^google/gemini-[0-9.]+-pro(-latest)?$"),
    re.compile(r"^openai/gpt.*$"),
    re.compile(r"^openai/gpt-[0-9o]+(-mini)?$"),
    re.compile(r"^openai/gpt-[0-9.]+$"),
)

DEFAULT_SYSTEM_PROMPT = "Please act as a helpful AI assistant."


# Note: Starting a new User block right before the file name would probably
#       improve the cache-friendliness, however, it risks breakage if there are
#       (or will be) models where the APIs require alternating roles (e.g.
#       Perplexity's models as of August, 2025).
#
# TODO: handle when the replacement input or output contains block header lines
#       and further discussion is requested by the LLM.
REPLACE_PROMPT = """\
# === User ===

I will give you a file name and a set of lines from that file which are \
currently selected in my text editor. The selection is everything between the \
**very first** `--- BEGIN SELECTION ---` marker line and the **very last** \
`--- END SELECTION ---` marker line, even if either or both markers also \
appear inside the selection.

Your task:

 * Carefully read these lines.
 * Think about what needs to be done here, step-by-step.
 * Briefly explain your reasoning.
 * Show me the exact lines that should replace the entire selection.

Use `--- BEGIN REPLACEMENT ---` and `--- END REPLACEMENT ---` lines for \
marking the beginning and the end of your suggestion, similarly to how the \
selection is provided below. **Mark your suggested replacement with exactly \
these characters**, because a plugin in my editor will automatically replace \
the selected lines with whatever appears between the very first \
`--- BEGIN REPLACEMENT ---` marker and the very last `--- END REPLACEMENT ---` \
marker.

Therefore, it is crucial that you suggest **no more than one replacement**. If \
you suggest none, however, then it will be interpreted by the plugin as your \
way of indicating that you want to further discuss the problem before \
providing a solution, e.g. due to insufficient or ambiguous information, or \
because of the availability of multiple valid approaches with different \
trade-offs, etc.

Note that even when the plugin can successfully perform the replacement, your \
reasoning and explanation will still be shown to me.

File name: {FILE_NAME!r}

Selected lines:

--- BEGIN SELECTION ---
{LINES}
--- END SELECTION ---
"""


def main(argv):
    global is_quiet

    exit_code = 0

    try:
        parser = argparse.ArgumentParser(
            prog="ai-cat.py",
            description="A simple and stupid, Vim-friendly, Markdown-based command-line client for popular LLM AI chatbot APIs.",
        )
        parser.add_argument(
            "-d",
            "--dump-http",
            dest="dump_http",
            help="Dump all HTTP traffic into the specified file.",
        )
        parser.add_argument(
            "-q",
            "--quiet",
            action="store_true",
            dest="quiet",
            help="Suppress all informational output.",
        )
        parser.add_argument(
            "-o",
            "--response-only",
            action="store_true",
            dest="response_only",
            help="Do not output the entire conversation in stdio mode, show only the AI's response.",
        )
        subparsers = parser.add_subparsers(dest="command")

        interactive_parser = subparsers.add_parser(
            "interactive",
            help="Interactive mode. (The default when stdin is a TTY.)"
        )
        interactive_parser.add_argument(
            "question",
            nargs=argparse.REMAINDER,
            help="First question to ask.",
        )

        stdio_parser = subparsers.add_parser(
            "stdio",
            help=(
                "Read conversation from stdin, output response to stdout."
                " (The default when stdin is not a TTY.)"
            )
        )

        replace_parser = subparsers.add_parser(
            "replace",
            help=(
                "Read lines from stdin, and using the given file name as"
                " contextual information, suggest replacement lines on stdout,"
                " or return 1 to indicate that the AI needs further"
                " discussion. In the latter case, the entire conversation is"
                " printed to stdout."
            )
        )
        replace_parser.add_argument(
            "file_name",
            nargs=argparse.REMAINDER,
            help="Name of the file in which the lines to be replaced appear.",
        )

        if len(argv) > 0:
            argv.pop(0)

        parsed_argv = parser.parse_args(argv)

        http_logger = (
            NoOpHttpLogger()
            if not parsed_argv.dump_http
            else FileHttpLogger(parsed_argv.dump_http)
        )

        if parsed_argv.quiet:
            is_quiet = True

        state = load_state()

        if state is None:
            return EXIT_CODE_ERROR

        api_keys_state_file, models, models_cache_updated, servers, settings, system_prompt, editor_state_file = state

        api_keys = collect_api_keys(api_keys_state_file)
        editor = find_editor(editor_state_file)

        ai_client_cls = {
            "anthropic": AnthropicClient,
            "deepseek": DeepSeekClient,
            "google": GoogleClient,
            "mistral": MistralClient,
            "moonshot": MoonshotAiClient,
            "openai": OpenAiClient,
            "openrouter": OpenRouterClient,
            "perplexity": PerplexityClient,
            "xai": XAiClient,
        }

        ai_clients = {}

        for name, api_key in api_keys.items():
            if name not in ai_client_cls:
                continue

            ai_clients[name] = ai_client_cls[name](api_key)
            ai_clients[name].http_logger = http_logger

        for alias, server in servers.items():
            if alias in ai_clients:
                raise ValueError(f"Custom server alias collision; {alias=!r}")

            url = (
                get_item(server, "url", "http://localhost:8080", str)
                    .rstrip("/")
            )
            server_type = get_item(server, "type", "chat", str)
            role_names = get_item(server, "roles", [], list)

            if server_type != "chat" and server_type != "responses":
                raise ValueError(
                    "Unsupported custom server type,"
                    " must be either \"chat\" or \"responses\","
                    f" got {server_type=!r}"
                )

            roles = {
                MessageType.SYSTEM: get_item(role_names, "0", "system", str),
                MessageType.USER: get_item(role_names, "1", "user", str),
                MessageType.AI: get_item(role_names, "2", "assistant", str),
            }

            ai_clients[alias] = (
                GenericChatClient(url, roles)
                if server_type == "chat"
                else GenericResponsesClient(url, roles)
            )

        models, models_cache_updated = ensure_up_to_date_models(
            ai_clients,
            models,
            models_cache_updated
        )

        models_list = [key for key in ai_clients.keys()]

        for provider, provider_models in models.items():
            models_list.extend([f"{provider}/{model}" for model in provider_models])

        messenger = AiMessenger(ai_clients, models_list, system_prompt)

        apply_settings(messenger, settings)

        command = parsed_argv.command

        if command is None:
            command = "interactive" if sys.stdin.isatty() else "stdio"

        if command == "interactive":
            question = getattr(parsed_argv, "question", "")
            exit_code = cmd_interactive(messenger, question, editor)

        elif command == "stdio":
            response_only = getattr(parsed_argv, "response_only", False)
            exit_code = cmd_stdio(messenger, response_only)

        elif command == "replace":
            exit_code = cmd_replace(messenger, parsed_argv.file_name)

        settings = {
            "cache": messenger.get_cache(),
            "model": messenger.get_model(),
            "notes": messenger.get_notes(),
            "reasoning": messenger.get_reasoning(),
            "streaming": messenger.get_streaming(),
            "temperature": messenger.get_temperature(),
        }

        try:
            save_state(
                api_keys_state_file,
                models,
                models_cache_updated,
                servers,
                settings,
                editor_state_file,
            )

        except Exception as exc:
            error(f"Unable to save state in {STATE_FILE_NAME!r}: {type(exc)}: {exc}")

    except Exception:
        traceback.print_exc()

        return EXIT_CODE_ERROR

    return exit_code


def info(message: str, end=os.linesep):
    if is_quiet:
        return

    print(message, end=end, file=sys.stderr)


def error(message: str):
    print(message, file=sys.stderr)


class WrappingPrinter:
    @staticmethod
    def get_wrapping_width():
        try:
            return max(20, min(80, int(os.get_terminal_size()[0])))

        except:
            return 80

    def __init__(self):
        self._width = 80
        self._column = 0

    def set_width(self, width: int):
        self._width = max(12, int(width))

    def print(self, text, end=os.linesep, file=sys.stdout, flush=False):
        is_in_code_block = False
        text += end

        ends_with_newline = text.endswith("\n") or text.endswith("\r")
        lines = text.splitlines(keepends=True)

        for i, line in enumerate(lines):
            if line.startswith("```"):
                is_in_code_block = not is_in_code_block

            if is_in_code_block or line.strip() == "":
                self._print_impl(line, end="", file=file, flush=flush)

                if i < len(lines) - 1 or ends_with_newline:
                    self._column = 0

            else:
                if self._column >= self._width:
                    self._column = 0
                    self._print_impl("", file=file, flush=flush)

                pad = ("a" * (self._column - 1) + " ") if self._column > 1 else ""

                padded_line = pad + line

                wrapped = textwrap.wrap(
                    padded_line,
                    width=self._width,
                    drop_whitespace=False,
                    expand_tabs=False,
                    replace_whitespace=False,
                )

                for j, chunk in enumerate(wrapped):
                    if j == 0:
                        chunk = chunk[len(pad):]

                    chunk += "" if j == len(wrapped) - 1 else os.linesep

                    if j > 0 and chunk.startswith(" "):
                        chunk = chunk[1:]

                    self._print_impl(chunk, end="", file=file, flush=flush)

                    if chunk.endswith("\n") or chunk.endswith("\r"):
                        self._column = 0
                    else:
                        self._column += len(chunk)

    def _print_impl(self, text, end=os.linesep, file=sys.stdout, flush=False):
        print(text, end=end, file=file, flush=flush)


def get_item(
        container: typing.Any,
        path: str,
        default=None,
        expect_type=None
) -> typing.Any:
    """
    Extract data from nested dicts and lists based on a dot-separated
    path string. See TestGetItem for examples.
    """

    if path == "." or path == "":
        return container

    path = path.split(".")

    for key in path:
        if isinstance(container, collections.abc.Mapping):
            if key in container:
                container = container[key]

            else:
                return default

        elif isinstance(container, collections.abc.Sequence):
            key = int(key)

            if key < len(container):
                container = container[key]

            else:
                return default

        else:
            return default

    if expect_type is not None:
        if not isinstance(container, expect_type):
            return default

    return container


class HttpError(Exception):
    def __init__(self, status, reason, body):
        super().__init__(f"HTTP error: {status} ({reason}) - body: {body}")

        self.status = status
        self.reason = reason
        self.body = body


class Reasoning(str, enum.Enum):
    DEFAULT = "default"
    OFF = "off"
    ON = "on"


class Streaming(str, enum.Enum):
    OFF = "off"
    ON = "on"


class Cache(str, enum.Enum):
    DEFAULT = "default"
    ON = "on"


class Notes(str, enum.Enum):
    ON = "on"
    OFF = "off"


class MessageType(str, enum.Enum):
    SYSTEM = "system"
    SETTINGS = "settings"
    USER = "user"
    AI = "ai"
    AI_REASONING = "ai_reasoning"
    AI_STATUS = "ai_status"


@dataclasses.dataclass
class Message:
    type: MessageType
    text: str


@dataclasses.dataclass
class AiResponse:
    is_delta: bool
    is_reasoning: bool
    is_status: bool
    text: str


class HttpLogger:
    def log_request(self, method, url, headers, body):
        raise NotImplementedError()

    def log_response_headers(self, status, headers):
        raise NotImplementedError()

    def log_response_body_chunk(self, chunk):
        raise NotImplementedError()


class NoOpHttpLogger(HttpLogger):
    def log_request(self, method, url, headers, body):
        pass

    def log_response_headers(self, status, headers):
        pass

    def log_response_body_chunk(self, chunk):
        pass


class FileHttpLogger(HttpLogger):
    def __init__(self, filename: str):
        self._filename = filename

    def log_request(self, method, url, headers, body):
        with open(self._filename, "a") as f:
            print("# Request:", file=f)
            print(f"{method} {url}", file=f)

            for name, value in headers:
                print(f"{name}: {value}", file=f)

            print("", file=f)
            print(repr(body), file=f)
            print("", file=f)

    def log_response_headers(self, status, headers):
        with open(self._filename, "a") as f:
            print(f"# Response headers ({status}):", file=f)

            for name, value in headers:
                print(f"{name}: {value}", file=f)

            print("", file=f)

    def log_response_body_chunk(self, chunk):
        with open(self._filename, "a") as f:
            print(f"# Response body chunk:", file=f)
            print(repr(chunk), file=f)
            print("", file=f)


class AiClient:
    def __init__(self):
        self.http_logger = NoOpHttpLogger()
        self._cache_key = None

    def set_cache_key(self, cache_key: typing.Optional[str]):
        self._cache_key = cache_key

    def get_cache_key(self) -> typing.Optional[str]:
        return self._cache_key

    def list_models(self) -> collections.abc.Sequence[str]:
        raise NotImplementedError()

    def respond(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        raise NotImplementedError()

    def respond_streaming(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        raise NotImplementedError()

    def http_sse(
            self,
            method: str,
            url: str,
            headers: typing.Optional[typing.Dict[str, str]]=None,
            body: typing.Optional[bytes]=None,
            bufsize: int=4096,
    ) -> typing.Iterator[tuple[str, str]]:
        buffer = b""

        for chunk in self.http_request_buffered(method, url, headers, body, bufsize=bufsize):
            if chunk:
                buffer += chunk

            elif len(buffer.strip()) > 0:
                buffer += b"\n\n"

            buffer = buffer.replace(b"\r\n", b"\n").replace(b"\r", b"\n")

            while b"\n\n" in buffer:
                block, buffer = buffer.split(b"\n\n", 1)

                event_type = ""
                data = ""

                for line in block.split(b"\n"):
                    line = line.decode("utf-8", errors="ignore")

                    if line.startswith("event: "):
                        event_type = line[7:].strip()

                    elif line.startswith("data: "):
                        data += line[6:]

                yield event_type, data

    def http_request_buffered(
            self,
            method: str,
            url: str,
            headers: typing.Optional[typing.Dict[str, str]]=None,
            body: typing.Optional[bytes]=None,
            bufsize: int=65536,
    ) -> typing.Iterator[bytes]:
        parsed_url = urllib.parse.urlparse(url)
        conn = (
            http.client.HTTPSConnection(parsed_url.netloc)
            if parsed_url.scheme == "https"
            else http.client.HTTPConnection(parsed_url.netloc)
        )

        path = parsed_url.path

        if parsed_url.query:
            path += "?" + parsed_url.query

        self.http_logger.log_request(method, url, headers.items(), body)

        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()

        if resp.status != 200:
            raise HttpError(resp.status, resp.reason, resp.read().decode())

        self.http_logger.log_response_headers(resp.status, resp.getheaders())

        chunk = True

        while chunk:
            chunk = resp.read(bufsize)
            self.http_logger.log_response_body_chunk(chunk)

            yield chunk

    def http_request(
            self,
            method: str,
            url: str,
            headers: typing.Optional[typing.Dict[str, str]]=None,
            body: typing.Optional[bytes]=None,
            bufsize: int=65536,
    ) -> bytes:
        response = b""

        for chunk in self.http_request_buffered(method, url, headers or {}, body, bufsize):
            response += chunk

        return response

    @staticmethod
    def extract_status(data, paths: typing.Iterator[str]) -> typing.Dict[str, typing.Any]:
        status = {}

        for path in paths:
            value = get_item(data, path)

            if value is not None and value != "":
                status[path] = value

        return status

    @staticmethod
    def compile_status(status: typing.Dict[str, typing.Any]) -> typing.Iterator[AiResponse]:
        if len(status) > 0:
            status_text = (
                "```\n"
                + ("\n".join(f"{path}: {value}" for path, value in status.items()))
                + "\n```"
            )

            yield AiResponse(
                is_delta=False,
                is_reasoning=False,
                is_status=True,
                text=status_text,
            )


class OpenAiCompatibleClientFlavor:
    def __init__(
            self,
            ai_client,
            roles: typing.Dict[str, str],
    ):
        self._ai_client = ai_client
        self._roles = roles

    def build_request_body(
            self, cache_key, model, conversation, temperature, reasoning, stream
    ) -> typing.Dict:
        raise NotImplementedError()

    def _convert_conversation(self, conversation) -> typing.List:
        raise NotImplementedError()

    def process_complete_response(
            self,
            response_bytes: str,
            status: typing.Dict[str, typing.Any],
    ) -> typing.Iterator[AiResponse]:
        yield from self._process_complete_response(response_bytes, ".", status)

    def _process_complete_response(
            self,
            response_bytes: str,
            path: str,
            status: typing.Dict[str, typing.Any],
    ) -> typing.Iterator[AiResponse]:
        raise NotImplementedError()

    def process_stream_event(
            self,
            event_type: str,
            data_bytes: str,
            status: typing.Dict[str, str],
    ) -> typing.Iterator[AiResponse]:
        raise NotImplementedError()


class OpenAiCompatibleClientChatFlavor(OpenAiCompatibleClientFlavor):
    def build_request_body(
            self, cache_key, model, conversation, temperature, reasoning, stream
    ) -> typing.Dict:
        body = {
            "messages": self._convert_conversation(conversation),
            "stream": stream,
        }

        if model is not None:
            body["model"] = model

        if cache_key is not None:
            body["prompt_cache_key"] = cache_key

        if abs(temperature - 1.0) > 1e5:
            body["temperature"] = temperature

        if reasoning == Reasoning.OFF:
            body["reasoning_effort"] = "none"

        elif reasoning == Reasoning.ON:
            body["reasoning_effort"] = "medium"

        return body

    def _convert_conversation(self, conversation) -> typing.List:
        return [
            {
                "role": self._roles.get(message.type, "user"),
                "content": message.text,
            }
            for message in conversation
        ]

    def _process_complete_response(
            self,
            response_bytes: str,
            path: str,
            status: typing.Dict[str, typing.Any],
    ) -> typing.Iterator[AiResponse]:
        yield from self._process_response(
            response_bytes, "message", status, is_delta=False,
        )

    def _process_response(
            self,
            response_bytes: str,
            path: str,
            status: typing.Dict[str, typing.Any],
            is_delta: bool,
    ) -> typing.Iterator[AiResponse]:
        try:
            response = json.loads(response_bytes)

        except json.JSONDecodeError:
            pass

        else:
            yield from self._process_response_object(
                response, path, status, is_delta
            )

    def _process_response_object(
            self,
            response: object,
            path: str,
            status: typing.Dict[str, typing.Any],
            is_delta: bool,
    ) -> typing.Iterator[AiResponse]:
        status.update(
            self._ai_client.extract_status(
                response, self._ai_client.status_paths
            ),
        )

        for output in get_item(response, "choices", []):
            role = get_item(output, path + ".role", "assistant")

            if role != "assistant":
                continue

            content = get_item(output, path + ".content")
            reasoning = get_item(output, path + ".reasoning_content")
            status.update(
                self._ai_client.extract_status(
                    output, self._ai_client.status_paths
                ),
            )

            if reasoning is not None:
                yield AiResponse(
                    is_delta=is_delta,
                    is_reasoning=True,
                    is_status=False,
                    text=reasoning,
                )

            if content is None:
                continue

            if isinstance(content, str):
                yield AiResponse(
                    is_delta=is_delta,
                    is_reasoning=False,
                    is_status=False,
                    text=content,
                )

                continue

            if not isinstance(content, collections.abc.Sequence):
                continue

            for item in content:
                item_type = get_item(item, "type")

                if item_type == "text":
                    text = get_item(item, "text")

                    if text is not None:
                        yield AiResponse(
                            is_delta=is_delta,
                            is_reasoning=False,
                            is_status=False,
                            text=text,
                        )

                elif item_type == "thinking":
                    for thinking in get_item(item, "thinking", []):
                        if get_item(thinking, "type") == "text":
                            text = get_item(thinking, "text")

                            if text is not None:
                                yield AiResponse(
                                    is_delta=is_delta,
                                    is_reasoning=True,
                                    is_status=False,
                                    text=text,
                                )

    def process_stream_event(
            self,
            event_type: str,
            data_bytes: str,
            status: typing.Dict[str, str],
    ) -> typing.Iterator[AiResponse]:
        yield from self._process_response(data_bytes, "delta", status, is_delta=True)


class OpenAiCompatibleClientResponsesFlavor(OpenAiCompatibleClientFlavor):
    def build_request_body(
            self, cache_key, model, conversation, temperature, reasoning, stream
    ) -> typing.Dict:
        conversation = self._convert_conversation(conversation)

        if cache_key is not None:
            for message in conversation:
                for content in message["content"]:
                    content["prompt_cache_breakpoint"] = {"mode": "explicit"}

        body = {
            "input": conversation,
            "stream": stream,
        }

        if model is not None:
            body["model"] = model

        if cache_key is not None:
            body["prompt_cache_key"] = cache_key

        if abs(temperature - 1.0) > 1e5:
            body["temperature"] = temperature

        if reasoning == Reasoning.OFF:
            body["reasoning"] = {"effort": "none"}

        elif reasoning == Reasoning.ON:
            body["reasoning"] = {"effort": "medium"}

        return body

    def _convert_conversation(self, conversation) -> typing.List:
        return [
            {
                "type": "message",
                "role": self._roles.get(message.type, "user"),
                "content": [
                    {
                        "type": (
                            "input_text"
                            if (
                                message.type == MessageType.SYSTEM
                                or message.type == MessageType.USER
                            ) else "output_text"
                        ),
                        "text": message.text,
                    },
                ],
            }
            for message in conversation
        ]

    def _process_complete_response(
            self,
            response_bytes: str,
            path: str,
            status: typing.Dict[str, typing.Any],
    ) -> typing.Iterator[AiResponse]:
        try:
            response = json.loads(response_bytes)

        except json.JSONDecodeError:
            pass

        else:
            response = get_item(response, path)

            for output in get_item(response, "output", []):
                if get_item(output, "type") != "message":
                    continue

                for content in get_item(output, "content", []):
                    if get_item(content, "type") != "output_text":
                        continue

                    text = get_item(content, "text", "")

                    yield AiResponse(
                        is_delta=False,
                        is_reasoning=False,
                        is_status=False,
                        text=text,
                    )

            status.update(
                self._ai_client.extract_status(
                    response, self._ai_client.status_paths,
                ),
            )

    def process_stream_event(
            self,
            event_type: str,
            data_bytes: str,
            status: typing.Dict[str, str],
    ) -> typing.Iterator[AiResponse]:
        if event_type == "response.output_text.delta":
            try:
                text = get_item(json.loads(data_bytes), "delta", "")

            except json.JSONDecodeError:
                pass

            else:
                yield AiResponse(
                    is_delta=True,
                    is_reasoning=False,
                    is_status=False,
                    text=text,
                )

        elif event_type == "response.created" or event_type == "response.in_progress":
            try:
                data = get_item(json.loads(data_bytes), "response")

            except json.JSONDecodeError:
                pass

            else:
                status.update(
                    self._ai_client.extract_status(
                        data, self._ai_client.status_paths,
                    ),
                )

        elif event_type == "response.completed":
            yield from self._process_complete_response(
                data_bytes, "response", status,
            )


class OpenAiCompatibleClient(AiClient):
    def __init__(
            self,
            api_key: str,
            models_url: str,
            chat_url: typing.Optional[str]=None,
            responses_url: typing.Optional[str]=None,
            roles: typing.Optional[typing.Dict[str, str]]=None,
            status_paths: tuple[str]=(),
            model_url: typing.Optional[str]=None,
            flavor: typing.Optional[OpenAiCompatibleClientFlavor]=None,
    ):
        super().__init__()

        assert (
            (chat_url is None and responses_url is not None)
            or (chat_url is not None and responses_url is None)
        ), f"Either chat_url or responses_url must be None, got {chat_url=!r} and {responses_url=!r}"

        self._api_key = api_key
        self._models_url = models_url

        self.status_paths = status_paths

        self._roles = self.build_roles(roles)

        self._flavor = None
        self._model_url = None

        if chat_url is not None:
            self._model_url = chat_url
            self._flavor = OpenAiCompatibleClientChatFlavor(
                ai_client=self, roles=self._roles,
            )

        elif responses_url is not None:
            self._model_url = responses_url
            self._flavor = OpenAiCompatibleClientResponsesFlavor(
                ai_client=self, roles=self._roles,
            )

        elif flavor is not None and model_url is not None:
            self._model_url = model_url
            self._flavor = flavor

        else:
            raise ValueError(
                "Either chat_url, responses_url, or a pair of flavor and model_url must be provided"
            )

    @staticmethod
    def build_roles(
            overrides: typing.Optional[typing.Dict[str, str]]=None,
    ) -> typing.Dict[str, str]:
        roles = {
            MessageType.SYSTEM: "developer",
            MessageType.USER: "user",
            MessageType.AI: "assistant",
        }

        if overrides is not None:
            roles.update(overrides)

        return roles

    def _build_request_headers(self):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        if self._api_key != "":
            headers["Authorization"] = "Bearer " + self._api_key

        return headers

    def list_models(self) -> collections.abc.Sequence[str]:
        return [model["id"] for model in self.list_models_raw()]

    def list_models_raw(self) -> collections.abc.Sequence[collections.abc.Mapping]:
        raw_response = self.http_request(
            "GET",
            self._models_url,
            headers=self._build_request_headers(),
        )
        response = json.loads(raw_response)

        return [
            model
            for model in get_item(response, "data", [])
            if get_item(model, "object", "") == "model"
        ]

    def respond(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model, conversation, temperature, reasoning, stream=False,
        )
        response = self.http_request(
            "POST", self._model_url, headers, json.dumps(body).encode("utf-8")
        )
        status = {}

        yield from self._flavor.process_complete_response(response, status)
        yield from self.compile_status(status)

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers = self._build_request_headers()
        body = self._flavor.build_request_body(
            self._cache_key, model, conversation, temperature, reasoning, stream
        )

        return headers, body

    def respond_streaming(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model, conversation, temperature, reasoning, stream=True,
        )
        stream = self.http_sse(
            "POST", self._model_url, headers, json.dumps(body).encode("utf-8")
        )
        status = {}

        for event_type, data_bytes in stream:
            yield from self._flavor.process_stream_event(
                event_type, data_bytes, status
            )

        yield from self.compile_status(status)


class AnthropicClient(AiClient):
    # https://docs.anthropic.com/en/api/messages
    # https://console.anthropic.com/settings/limits

    URL_CHAT = "https://api.anthropic.com/v1/messages"
    URL_MODELS = "https://api.anthropic.com/v1/models?limit=1000"

    STATUS_PATHS = (
        "delta.stop_reason",
        "id",
        "message.id",
        "message.model",
        "message.role",
        "message.usage.cache_creation_input_tokens",
        "message.usage.cache_read_input_tokens",
        "message.usage.input_tokens",
        "message.usage.output_tokens",
        "message.usage.service_tier",
        "model",
        "role",
        "stop_reason",
        "usage.cache_creation_input_tokens",
        "usage.cache_read_input_tokens",
        "usage.input_tokens",
        "usage.output_tokens",
        "usage.service_tier",
    )

    def __init__(self, api_key: str):
        super().__init__()

        self._api_key = api_key

    def list_models(self) -> collections.abc.Sequence[str]:
        raw_response = self.http_request(
            "GET",
            self.URL_MODELS,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        response = json.loads(raw_response)

        return [
            model["id"]
            for model in get_item(response, "data", [])
            if model["type"] == "model"
        ]

    def respond(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model,
            conversation,
            temperature,
            reasoning,
            stream=False,
        )
        response_bytes = self.http_request("POST", self.URL_CHAT, headers, body)

        try:
            response = json.loads(response_bytes)

        except json.JSONDecodeError:
            pass

        else:
            for content in get_item(response, "content", []):
                content_type = get_item(content, "type")

                if content_type == "text":
                    yield AiResponse(
                        is_delta=False,
                        is_reasoning=False,
                        is_status=False,
                        text=get_item(content, "text", "")
                    )

                elif content_type == "thinking":
                    yield AiResponse(
                        is_delta=False,
                        is_reasoning=True,
                        is_status=False,
                        text=get_item(content, "thinking", ""),
                    )

            yield from self.compile_status(
                self.extract_status(response, self.STATUS_PATHS)
            )

    def respond_streaming(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model,
            conversation,
            temperature,
            reasoning,
            stream=True,
        )
        status = {}

        for event_type, data_bytes in self.http_sse("POST", self.URL_CHAT, headers, body):
            try:
                data = json.loads(data_bytes)

            except json.JSONDecodeError:
                continue

            status.update(self.extract_status(data, self.STATUS_PATHS))

            if event_type == "content_block_start":
                content_type = get_item(data, "content_block.type")

                if content_type == "thinking":
                    yield AiResponse(
                        is_delta=True,
                        is_reasoning=True,
                        is_status=False,
                        text=get_item(data, "content_block.thinking", ""),
                    )

                elif content_type == "text":
                    yield AiResponse(
                        is_delta=True,
                        is_reasoning=False,
                        is_status=False,
                        text=get_item(data, "content_block.text", ""),
                    )

            elif event_type == "content_block_delta":
                delta_type = get_item(data, "delta.type")

                if delta_type == "thinking_delta":
                    yield AiResponse(
                        is_delta=True,
                        is_reasoning=True,
                        is_status=False,
                        text=get_item(data, "delta.thinking", ""),
                    )

                elif delta_type == "text_delta":
                    yield AiResponse(
                        is_delta=True,
                        is_reasoning=False,
                        is_status=False,
                        text=get_item(data, "delta.text", ""),
                    )

        yield from self.compile_status(status)

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "extended-cache-ttl-2025-04-11",
        }
        system_prompt, messages = self._convert_conversation(conversation)

        body = {
            "temperature": temperature,
            "stream": stream,
            "messages": messages,
            "max_tokens": 32000,
        }

        if model is not None:
            body["model"] = model

        if system_prompt is not None:
            body["system"] = system_prompt

        if reasoning == Reasoning.OFF:
            body["thinking"] = {"type": "disabled"}

        elif reasoning == Reasoning.ON:
            body["thinking"] = {
                "type": "enabled",
                "budget_tokens": 16000,
            }

        return headers, json.dumps(body).encode("utf-8")

    def _convert_conversation(self, conversation) -> typing.List:
        messages = []
        system_prompt = None
        remaining_cached_block = 4

        for message in conversation:
            if message.type == MessageType.SYSTEM:
                system_prompt, remaining_cached_block = self._wrap_text(
                    message.text,
                    remaining_cached_block,
                )

            else:
                text, remaining_cached_block = self._wrap_text(
                    message.text,
                    remaining_cached_block,
                )
                messages.append(
                    {
                        "role": "assistant" if message.type == MessageType.AI else "user",
                        "content": text,
                    }
                )

        return system_prompt, messages

    def _wrap_text(self, text: str, remaining_cached_block: int) -> typing.List:
        if self._cache_key is not None and remaining_cached_block > 0:
            wrapped_text = [
                {
                    "type": "text",
                    "text": text,
                    "cache_control": {"type": "ephemeral"},
                },
            ]

            return wrapped_text, remaining_cached_block - 1

        return [{"type": "text", "text": text}], 0


class DeepSeekClient(OpenAiCompatibleClient):
    # https://api-docs.deepseek.com/api/create-chat-completion

    URL_CHAT = "https://api.deepseek.com/chat/completions"
    URL_MODELS = "https://api.deepseek.com/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            chat_url=self.URL_CHAT,
            status_paths=(
                "created",
                "finish_reason",
                "id",
                "model",
                "system_fingerprint",
                "usage.completion_tokens",
                "usage.completion_tokens_details.reasoning_tokens",
                "usage.prompt_cache_hit_tokens",
                "usage.prompt_cache_miss_tokens",
                "usage.prompt_tokens",
                "usage.prompt_tokens_details.cached_tokens",
                "usage.total_tokens",
            ),
            roles={
                MessageType.SYSTEM: "system",
            },
        )

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, Reasoning.DEFAULT, stream
        )

        if reasoning == Reasoning.OFF:
            body["thinking"] = {"type": "disabled"}

        elif reasoning == Reasoning.ON:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = "high"

        return headers, body


class GenericChatClient(OpenAiCompatibleClient):
    def __init__(self, base_url: str, roles: typing.Dict[str, str]):
        super().__init__(
            api_key="",
            models_url=base_url + "/v1/models",
            chat_url=base_url + "/v1/chat/completions",
            roles=roles,
            status_paths=(
                "usage.prompt_tokens",
                "usage.total_tokens",
                "usage.completion_tokens",
                "finish_reason",
            ),
        )


class GenericResponsesClient(OpenAiCompatibleClient):
    def __init__(self, base_url: str, roles: typing.Dict[str, str]):
        super().__init__(
            api_key="",
            models_url=base_url + "/v1/models",
            responses_url=base_url + "/v1/responses",
            roles=roles,
            status_paths=(
                "usage.prompt_tokens",
                "usage.total_tokens",
                "usage.completion_tokens",
                "finish_reason",
            ),
        )


class GoogleClient(AiClient):
    # https://ai.google.dev/gemini-api/docs/text-generation
    # https://ai.google.dev/api/generate-content#method:-models.generatecontent

    URL_TPL_CHAT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    URL_TPL_CHAT_STREAM = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse&key={api_key}"
    URL_TPL_MODELS = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000&key={api_key}"

    HEADERS = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    STATUS_PATHS = (
        "finishReason",
        "modelVersion",
        "promptFeedback.blockReason",
        "responseId",
        "usageMetadata.cachedContentTokenCount",
        "usageMetadata.candidatesTokenCount",
        "usageMetadata.promptTokenCount",
        "usageMetadata.thoughtsTokenCount",
        "usageMetadata.toolUsePromptTokenCount",
        "usageMetadata.totalTokenCount",
    )

    def __init__(self, api_key: str):
        super().__init__()

        self._api_key = api_key

    def list_models(self) -> collections.abc.Sequence[str]:
        raw_response = self.http_request(
            "GET",
            self.URL_TPL_MODELS.format(api_key=self._api_key),
            headers=self.HEADERS,
        )
        response = json.loads(raw_response)

        return [
            model["name"].split("/", 1)[-1] if model["name"].startswith("models/") else model["name"]
            for model in get_item(response, "models", [])
            if "generateContent" in model.get("supportedGenerationMethods", [])
        ]

    def respond(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        if model is None:
            model = ""

        url = self.URL_TPL_CHAT.format(model=model, api_key= self._api_key)
        body = self._build_request_body(conversation, temperature, reasoning)
        response = self.http_request("POST", url, self.HEADERS, body)
        status = {}
        citations = []

        yield from self._process_response(response, status, citations, is_delta=True)
        yield from self._compile_status(status, citations)

    def respond_streaming(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        if model is None:
            model = ""

        url = self.URL_TPL_CHAT_STREAM.format(model=model, api_key= self._api_key)
        body = self._build_request_body(conversation, temperature, reasoning)
        status = {}
        citations = []

        for _, data in self.http_sse("POST", url, self.HEADERS, body):
            yield from self._process_response(data, status, citations, is_delta=True)

        yield from self._compile_status(status, citations)

    def _build_request_body(self, conversation, temperature, reasoning):
        system_prompt, contents = self._convert_conversation(conversation)

        body = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
            },
        }

        if system_prompt is not None:
            # As of August, 2025, the official documentation uses snake case,
            # for example, in the cURL example at
            # https://ai.google.dev/gemini-api/docs/text-generation#rest_2
            #
            # Though camel case also seems to work, let's keep to the format
            # that is used in the official docs.

            body["system_instruction"] = system_prompt

        if reasoning == Reasoning.OFF:
            body["generationConfig"]["thinkingConfig"] = {
                "includeThoughts": False,
                "thinkingBudget": 0,
            }

        elif reasoning == Reasoning.ON:
            body["generationConfig"]["thinkingConfig"] = {
                "includeThoughts": True,
            }

        return json.dumps(body).encode("utf-8")

    def _convert_conversation(
            self,
            conversation,
    ) -> tuple[typing.Optional[str], typing.List]:
        contents = []
        system_prompt = None

        for message in conversation:
            if message.type == MessageType.SYSTEM:
                system_prompt = {"parts": [{"text": message.text}]}

            else:
                contents.append(
                    {
                        "role": "model" if message.type == MessageType.AI else "user",
                        "parts": [{"text": message.text}],
                    }
                )

        return system_prompt, contents

    def _process_response(
            self,
            response_bytes: str,
            status: typing.Dict[str, typing.Any],
            citations: typing.List[str],
            is_delta: bool,
    ) -> typing.Iterator[AiResponse]:
        try:
            response = json.loads(response_bytes)

        except json.JSONDecodeError:
            pass

        else:
            for candidate in get_item(response, "candidates", []):
                if get_item(candidate, "content.role") != "model":
                    continue

                for part in get_item(candidate, "content.parts", []):
                    text = get_item(part, "text")

                    if text is not None:
                        yield AiResponse(
                            is_delta=True,
                            is_reasoning=get_item(part, "thought", False),
                            is_status=False,
                            text=text,
                        )

                status.update(self.extract_status(candidate, self.STATUS_PATHS))

                candidate_citations = get_item(
                    candidate,
                    "citationMetadata.citationSources",
                    [],
                )

                for candidate_citation in candidate_citations:
                    uri = get_item(candidate_citation, "uri")

                    if uri:
                        citations.append(uri)

                break

            status.update(self.extract_status(response, self.STATUS_PATHS))

    def _compile_status(
            self,
            status: typing.Dict[str, typing.Any],
            citations: typing.List[str],
    ) -> typing.Iterator[AiResponse]:
        if len(citations) == 0:
            yield from super().compile_status(status)

        else:
            # Citations are stored in the status message because they are
            # usually not directly referenced in the response text.
            citations_text = (
                "Citations:\n"
                + (
                    "\n".join(
                        f"{i+1}. {citation}"
                        for i, citation in enumerate(dict.fromkeys(citations).keys())
                    )
                )
            )
            responses = list(self.compile_status(status))

            if len(responses) == 0:
                yield AiResponse(
                    is_delta=False,
                    is_reasoning=False,
                    is_status=True,
                    text=citations_text,
                )

            else:
                responses[0] = AiResponse(
                    is_delta=False,
                    is_reasoning=False,
                    is_status=True,
                    text=citations_text + "\n\n" + responses[0].text,
                )

                yield from responses


class MistralClient(OpenAiCompatibleClient):
    # https://docs.mistral.ai/api/endpoint/chat
    # https://docs.mistral.ai/api/endpoint/models

    URL_CHAT = "https://api.mistral.ai/v1/chat/completions"
    URL_MODELS = "https://api.mistral.ai/v1/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            chat_url=self.URL_CHAT,
            status_paths=(
                "usage.prompt_tokens",
                "usage.total_tokens",
                "usage.completion_tokens",
                "usage.prompt_token_details.cached_tokens",
                "finish_reason",
            ),
            roles={
                MessageType.SYSTEM: "system",
            },
        )

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, reasoning, stream
        )
        body["safe_prompt"] = False

        if reasoning == Reasoning.OFF:
            body["reasoning_effort"] = "none"

        elif reasoning == Reasoning.ON:
            body["reasoning_effort"] = "high"

        return headers, body


class MoonshotAiClient(OpenAiCompatibleClient):
    # https://platform.kimi.ai/docs/get-your-api-key

    URL_CHAT = "https://api.moonshot.ai/v1/chat/completions"
    URL_MODELS = "https://api.moonshot.ai/v1/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            chat_url=self.URL_CHAT,
            status_paths=(
                "created",
                "finish_reason",
                "id",
                "model",
                "usage.completion_tokens",
                "usage.completion_tokens_details.reasoning_tokens",
                "usage.prompt_tokens",
                "usage.prompt_tokens_details.cached_tokens",
                "usage.prompt_tokens_details.cache_write_tokens",
                "usage.total_tokens",
            ),
            roles={
                MessageType.SYSTEM: "system",
            },
        )

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, Reasoning.DEFAULT, stream
        )

        if reasoning == Reasoning.OFF:
            body["thinking"] = {"type": "disabled"}

        elif reasoning == Reasoning.ON:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = "high"

        return headers, body


class OpenAiClient(OpenAiCompatibleClient):
    # https://platform.openai.com/docs/guides/text?api-mode=responses
    # https://platform.openai.com/docs/api-reference/responses/create

    URL_CHAT = "https://api.openai.com/v1/responses"
    URL_MODELS = "https://api.openai.com/v1/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            responses_url=self.URL_CHAT,
            status_paths=(
                "created_at",
                "error.code",
                "error.message",
                "id",
                "incomplete_details.reason",
                "max_output_tokens",
                "max_tool_calls",
                "model",
                "prompt_cache_key",
                "reasoning.effort",
                "service_tier",
                "status",
                "text.format.type",
                "text.verbosity",
                "tool_choice",
                "truncation",
                "usage.input_tokens",
                "usage.input_tokens_details.cached_tokens",
                "usage.output_tokens",
                "usage.output_tokens_details.reasoning_tokens",
                "usage.total_tokens",
            ),
        )

    def list_models(self) -> collections.abc.Sequence[str]:
        return [
            model["id"]
            for model in super().list_models_raw()
            if model["owned_by"] != "openai-internal"
        ]

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, reasoning, stream
        )
        body["store"] = False

        return headers, body


class OpenRouterClient(OpenAiCompatibleClient):
    # https://openrouter.ai/docs/quickstart

    URL_CHAT = "https://openrouter.ai/api/v1/chat/completions"
    URL_MODELS = "https://openrouter.ai/api/v1/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            chat_url=self.URL_CHAT,
            status_paths=(
                "created",
                "finish_reason",
                "id",
                "model",
                "native_finish_reason",
                "provider",
                "refusal",
                "service_tier",
                "system_fingerprint",
                "usage.is_byok",
                "usage.completion_tokens",
                "usage.completion_tokens_details.reasoning_tokens",
                "usage.cost",
                "usage.cost_details.upstream_inference_cost",
                "usage.cost_details.upstream_inference_prompt_cost",
                "usage.cost_details.upstream_inference_completions_cost",
                "usage.prompt_tokens",
                "usage.prompt_tokens_details.cached_tokens",
                "usage.prompt_tokens_details.cache_write_tokens",
                "usage.total_tokens",
            ),
            roles={
                MessageType.SYSTEM: "system",
            },
        )

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, Reasoning.DEFAULT, stream
        )

        if reasoning == Reasoning.OFF:
            body["reasoning"] = {"type": "disabled", "effort": "none"}
            body["reasoning_effort"] = "none"

        elif reasoning == Reasoning.ON:
            body["reasoning"] = {"type": "enabled", "effort": "high"}
            body["reasoning_effort"] = "high"

        return headers, body

    def list_models_raw(self) -> collections.abc.Sequence[collections.abc.Mapping]:
        raw_response = self.http_request(
            "GET",
            self._models_url,
            headers=self._build_request_headers(),
        )
        response = json.loads(raw_response)

        return [
            model
            for model in get_item(response, "data", [])
        ]


class PerplexityClient(AiClient):
    # https://docs.perplexity.ai/api-reference/sonar-post

    URL_CHAT = "https://api.perplexity.ai/chat/completions"

    STATUS_PATHS = (
        "created",
        "finish_reason",
        "id",
        "model",
        "usage.citation_tokens",
        "usage.completion_tokens",
        "usage.num_search_queries",
        "usage.prompt_tokens",
        "usage.reasoning_tokens",
        "usage.search_context_size",
        "usage.total_tokens",
    )

    def __init__(self, api_key: str):
        super().__init__()

        self._api_key = api_key

    def list_models(self) -> collections.abc.Sequence[str]:
        return [
            "sonar",
            "sonar-pro",
            "sonar-reasoning-pro",
        ]

    def respond(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model,
            conversation,
            temperature,
            reasoning,
            stream=False,
        )
        response_bytes = self.http_request("POST", self.URL_CHAT, headers, body)

        try:
            response = json.loads(response_bytes)

        except json.JSONDecodeError:
            pass

        else:
            status = {}
            content = self._find_content(response, "message", status)
            status.update(self.extract_status(response, self.STATUS_PATHS))
            citations = self._format_citations(
                get_item(response, "citations", []),
                get_item(response, "search_results", []),
            )
            reasoning, text = self._extract_response_parts(content)[:2]

            if reasoning != "":
                yield AiResponse(
                    is_delta=False,
                    is_reasoning=True,
                    is_status=False,
                    text=reasoning,
                )

            # Citations and search results are often referenced in the response
            # text so we are handling them as an integral part of the text.
            yield AiResponse(
                is_delta=False,
                is_reasoning=False,
                is_status=False,
                text=citations + text,
            )

            yield from self.compile_status(status)

    def respond_streaming(
            self,
            model: typing.Optional[str],
            conversation: typing.Iterator[Message],
            temperature: float,
            reasoning: Reasoning,
    ) -> typing.Iterator[AiResponse]:
        headers, body = self._build_request(
            model,
            conversation,
            temperature,
            reasoning,
            stream=True,
        )

        reasoning_started = False
        old_text_started = False
        text_started = False
        citations = None
        status = {}

        for _, data_bytes in self.http_sse("POST", self.URL_CHAT, headers, body):
            try:
                data = json.loads(data_bytes)

            except json.JSONDecodeError:
                continue

            data_obj = get_item(data, "object")

            if data_obj != "chat.completion.chunk" and data_obj != "chat.completion":
                continue

            if citations is None:
                citations = self._format_citations(
                    get_item(data, "citations", []),
                    get_item(data, "search_results", []),
                )

            content = self._find_content(data, "delta", status)
            status.update(self.extract_status(data, self.STATUS_PATHS))

            old_text_started = text_started
            reasoning, text, reasoning_started, text_started = (
                self._extract_response_parts(
                    content,
                    reasoning_started,
                    text_started,
                )
            )

            if reasoning_started and reasoning != "":
                yield AiResponse(
                    is_delta=True,
                    is_reasoning=True,
                    is_status=False,
                    text=reasoning,
                )

            if text_started:
                if citations is not None and not old_text_started:
                    yield AiResponse(
                        is_delta=True,
                        is_reasoning=False,
                        is_status=False,
                        text=citations,
                    )

                yield AiResponse(
                    is_delta=True,
                    is_reasoning=False,
                    is_status=False,
                    text=text,
                )

        yield from self.compile_status(status)

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers = {
            "Authorization": "Bearer " + self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = {
            "temperature": temperature,
            "messages": self._convert_conversation(conversation),
            "return_related_questions": False,
            "stream": stream,
        }

        if model is not None:
            body["model"] = model

        return headers, json.dumps(body).encode("utf-8")

    def _convert_conversation(self, conversation) -> typing.List:
        roles = {
            MessageType.SYSTEM: "system",
            MessageType.USER: "user",
            MessageType.AI: "assistant",
        }

        return [
            {
                "role": roles.get(message.type, "user"),
                "content": message.text,
            }
            for message in conversation
        ]

    @staticmethod
    def _format_citations(citations, search_results):
        citations_text = ""
        search_results_text = ""

        if len(citations) > 0:
            citations_text = (
                "Citations:\n"
                + ("\n".join(f"{i + 1}. {url}" for i, url in enumerate(citations)))
                + "\n\n"
            )

        if len(search_results) > 0:
            search_results_text = (
                "Search results:\n"
                + (
                    "\n".join(
                        f"{i + 1}. {obj['title']} - {obj['url']}"
                        for i, obj in enumerate(search_results)
                    )
                )
                + "\n\n"
            )

        return citations_text + search_results_text

    def _find_content(self, response, key, status):
        content = None

        for choice in get_item(response, "choices", []):
            if get_item(choice, key + ".role", "assistant") != "assistant":
                continue

            content = get_item(choice, key + ".content")
            status.update(self.extract_status(choice, self.STATUS_PATHS))

            if content is not None:
                break

        return content

    @staticmethod
    def _extract_response_parts(content, reasoning_started=False, text_started=False):
        if content is None:
            return "", "", reasoning_started, text_started

        parts = ["", ""]
        part_idx = 0 if reasoning_started and not text_started else 1

        for line in content.splitlines(keepends=True):
            line_stripped = line.strip()

            if (not (reasoning_started or text_started)) and line_stripped == "":
                continue

            if (not text_started) and line_stripped == "<think>":
                part_idx = 0
                reasoning_started = True

            parts[part_idx] += line
            text_started = text_started or (part_idx == 1)

            if (not text_started) and line_stripped == "</think>":
                part_idx = 1
                text_started = True

        return parts[0], parts[1], reasoning_started, text_started


class XAiClient(OpenAiCompatibleClient):
    # https://docs.x.ai/docs/tutorial
    # https://docs.x.ai/docs/api-reference#chat-completions

    URL_CHAT = "https://api.x.ai/v1/chat/completions"
    URL_MODELS = "https://api.x.ai/v1/models"

    def __init__(self, api_key: str):
        super().__init__(
            api_key=api_key,
            models_url=self.URL_MODELS,
            chat_url=self.URL_CHAT,
            status_paths=(
                "created",
                "finish_reason",
                "id",
                "message.refusal",
                "model",
                "system_fingerprint",
                "usage.completion_tokens",
                "usage.completion_tokens_details.accepted_prediction_tokens",
                "usage.completion_tokens_details.audio_tokens",
                "usage.completion_tokens_details.reasoning_tokens",
                "usage.completion_tokens_details.rejected_prediction_tokens",
                "usage.num_sources_used",
                "usage.prompt_tokens",
                "usage.prompt_tokens_details.audio_tokens",
                "usage.prompt_tokens_details.cached_tokens",
                "usage.prompt_tokens_details.image_tokens",
                "usage.prompt_tokens_details.text_tokens",
                "usage.total_tokens",
            ),
            roles={
                MessageType.SYSTEM: "system",
            },
        )

    def _build_request(self, model, conversation, temperature, reasoning, stream):
        headers, body = super()._build_request(
            model, conversation, temperature, Reasoning.DEFAULT, stream
        )

        if stream:
            body["stream_options"] = {"include_usage": True}

        if reasoning == Reasoning.OFF:
            body["reasoning_effort"] = "none"

        elif reasoning == Reasoning.ON:
            body["reasoning_effort"] = "high"

        return headers, body


def load_state():
    info(f"Loading {STATE_FILE_NAME!r}...")

    try:
        with open(STATE_FILE_NAME, "r") as f:
            state = json.load(f)

        api_keys = get_item(state, "api_keys")

        if not isinstance(api_keys, collections.abc.Mapping):
            raise TypeError(f"api_keys must be a mapping")

        for key, value in api_keys.items():
            if not (isinstance(key, str) and isinstance(value, str)):
                raise TypeError(f"Unexpected API key format, expected string for {key!r}")

        supported_providers = set(ENV_VAR_NAMES.keys())
        configured_providers = set(api_keys.keys())
        unknown_providers = configured_providers.difference(supported_providers)

        if len(unknown_providers) > 0:
            raise ValueError(f"Unkown AI providers: {sorted(unknown_providers)}")

    except Exception as exc:
        error(f"Unable to read config from {STATE_FILE_NAME!r}: {type(exc)}: {exc}")
        error("")
        error("""\
Expected format (omit the API keys and settings that you don't need):

{
  "api_keys": {
    "anthropic": "Anthropic Claude API key here (https://console.anthropic.com/settings/keys)",
    "deepseek": "DeepSeek R1 API key here (https://platform.deepseek.com/api_keys)",
    "google": "Google Gemini API key here (https://aistudio.google.com/apikey)",
    "mistral": "Mistral AI API key here (https://admin.mistral.ai/organization/api-keys)",
    "moonshot": "Moonshot AI API key here (https://platform.kimi.ai/console/api-keys)",
    "openai": "OpenAI ChatGPT API key here (https://platform.openai.com/settings/organization/api-keys)",
    "perplexity": "Perplexity API key here (https://www.perplexity.ai/account/api/keys)",
    "xai": "xAI API key here (https://console.x.ai/team/default/api-keys)"
  },
  "servers": {
    "local-1": {
      "type": "chat",
      "url": "http://localhost:8001",
      "roles": ["developer", "user", "assistant"]
    },
    "local-2": {"type": "responses", "url": "http://localhost:8002"}
  }
}
""",
        )

        return None

    models_cache_updated = int(
        get_item(state, "models_updated", default=-1, expect_type=(int, float))
    )
    models = get_item(state, "models", default={}, expect_type=dict)

    if (
            not all(
                (
                    isinstance(provider, str)
                    and isinstance(provider_models, list)
                    and all(isinstance(model, str) for model in provider_models)
                )
                for provider, provider_models in models.items()
            )
    ):
        models = {}

    if models_cache_updated is None or len(models) == 0:
        models = None
        models_cache_updated = None

    servers = get_item(state, "servers", default={}, expect_type=dict)

    for alias, server in servers.items():
        if not (
                isinstance(server, collections.abc.Mapping)
                and all(
                    (isinstance(key, str) and isinstance(value, str))
                    or (
                        key == "roles"
                        and isinstance(value, collections.abc.Sequence)
                        and all(isinstance(role, str) for role in value)
                    )
                    for key, value in server.items()
                )
        ):
            raise TypeError(
                f"Unexpected format for custom server with {alias=!r};"
                " expected:"
                " {\"type\": \"chat\", \"url\": \"http://localhost:8080\","
                " \"roles\": [\"system\", \"user\", \"assistant\"]} or"
                " {\"type\": \"responses\", \"url\": \"http://localhost:8080\","
                " \"roles\": [\"system\", \"user\", \"assistant\"]}"
            )

    settings = get_item(state, "settings", default={}, expect_type=dict)
    settings = {
        "cache": get_item(settings, "cache", default=Cache.DEFAULT.value, expect_type=str),
        "model": get_item(settings, "model", default="", expect_type=str),
        "notes": get_item(settings, "notes", default=Notes.ON, expect_type=str),
        "reasoning": get_item(settings, "reasoning", default=Reasoning.DEFAULT.value, expect_type=str),
        "streaming": get_item(settings, "streaming", default=Streaming.OFF.value, expect_type=str),
        "temperature": float(get_item(settings, "temperature", default=1.0, expect_type=(int, float))),
    }

    editor = get_item(state, "editor")

    system_prompt = None

    if os.path.isfile(SYSTEM_PROMPT_FILE_NAME):
        info(f"Loading the system prompt from {SYSTEM_PROMPT_FILE_NAME!r}...")

        try:
            with open(SYSTEM_PROMPT_FILE_NAME, "r") as f:
                system_prompt = f.read().strip()

        except Exception as exc:
            info(f"Unable to read the system prompt from {SYSTEM_PROMPT_FILE_NAME!r}: {type(exc)}: {exc}")

    if not system_prompt:
        info(f"No system prompt found in {SYSTEM_PROMPT_FILE_NAME!r}, using a minimalistic one.")

        system_prompt = DEFAULT_SYSTEM_PROMPT

    return api_keys, models, models_cache_updated, servers, settings, system_prompt, editor


def save_state(
        api_keys_state_file: typing.Dict[str, str],
        models: typing.Dict[str, typing.List[str]],
        models_cache_updated: int,
        servers: typing.Dict[str, typing.Dict[str, str]],
        settings: typing.Dict[str, typing.Any],
        editor_state_file: str,
):
    info(f"Saving state into {STATE_FILE_NAME}...")

    state = {
        "api_keys": api_keys_state_file,
        "servers": servers,
        "settings": settings,
        "editor": editor_state_file,
        "models_updated": models_cache_updated,
        "models": models,
    }

    new_state_file = tempfile.NamedTemporaryFile(
        prefix="_ai-cat-",
        dir=os.path.dirname(STATE_FILE_NAME),
        mode="w+",
        delete=False,
    )

    with new_state_file:
        json.dump(state, new_state_file, indent=2)

    os.replace(new_state_file.name, STATE_FILE_NAME)


def collect_api_keys(
        api_keys_state_file: typing.Dict[str, str],
) -> typing.Dict[str, str]:
    api_keys = dict(api_keys_state_file)

    for provider, env_var_name in ENV_VAR_NAMES.items():
        api_key = os.getenv(env_var_name)

        if api_key is not None:
            info(f"Using {env_var_name} for {provider}.")
            api_keys[provider] = api_key

    return api_keys


def find_editor(editor_state_file) -> str:
    default_editor = "vi" if not IS_WINDOWS else "notepad.exe"

    if isinstance(editor_state_file, str) and len(editor_state_file) > 0:
        default_editor = editor_state_file

    return os.getenv("EDITOR", default_editor)


def ensure_up_to_date_models(
        ai_clients: typing.Dict[str, AiClient],
        models: typing.Optional[typing.Dict[str, typing.List[str]]],
        models_cache_updated: typing.Optional[float],
) -> collections.abc.Sequence[str]:
    now = int(time.time())

    if (
            models_cache_updated is None
            or models is None
            or abs(now - models_cache_updated) > MODELS_CACHE_TTL_SECONDS
            or set(ai_clients.keys()) != set(models.keys())
    ):
        info(f"Querying models...")

        models_cache_updated = now
        models = {}

        for provider, ai_client in ai_clients.items():
            info(f" * {provider}...")

            models[provider] = sorted(ai_client.list_models())

    return models, models_cache_updated


class StatusStr(str):
    pass


class AiMessenger:
    DEFAULT_TEMPERATURE = 1.0

    NOTES_HEADER = """\
# === Notes ===

 * Notes blocks are ignored and not preserved.
 * Only the last System block is kept, and it is moved to the beginning
   of the conversation.
 * If the System block is missing or empty, then the default system prompt is
   used.
 * AI reasonings are not sent back to the models.
 * The conversation will be continued only if the last block is a User block.
 * Responses are generated with the last value of each setting.

Available models:

"""

    BLOCK_HEADER_RE = re.compile(r"^# === (.*) ===$", re.IGNORECASE)

    RELEVANT_MESSAGE_TYPES = frozenset(
        (
            MessageType.SYSTEM,
            MessageType.USER,
            MessageType.AI,
        )
    )

    def __init__(
            self,
            ai_clients: typing.Dict[str, AiClient],
            models: collections.abc.Sequence[str],
            system_prompt: str,
    ):
        self._ai_clients = ai_clients
        self._provider = ""
        self._model = ""
        self._temperature = self.DEFAULT_TEMPERATURE
        self._reasoning = Reasoning.DEFAULT
        self._streaming = Streaming.OFF
        self._cache = Cache.DEFAULT
        self._notes = Notes.ON

        self._cache_key = None
        self._system_prompt = None
        self._set_system_prompt(str(system_prompt))

        self._messages = []
        self._models = self._load_models(models)
        self._sorted_models = list(sorted(self._models))

        self._select_default_model()
        self.init_conversation()

    def _set_system_prompt(self, system_prompt: str):
        self._system_prompt = system_prompt
        self._cache_key = (
            "ai-cat-"
            + hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]
        )

    def _load_models(self, models):
        loaded_models = set()

        for model in models:
            parts = model.split("/", 1)

            assert len(parts) <= 2, \
                f"Invalid model: {model}, must be in provider/model format!"

            provider = parts[0]

            if provider in self._ai_clients:
                loaded_models.add(model)

        return loaded_models

    def _select_default_model(self):
        for default_model_re in DEFAULT_MODEL_RE:
            for model in self._sorted_models:
                if default_model_re.match(model):
                    parts = model.split("/", 1)
                    self._provider = parts[0]
                    self._model = parts[1]

        if self._model == "" and len(self._sorted_models) > 0:
            parts = self._sorted_models[0].split("/", 1)
            self._provider = parts[0]
            self._model = parts[1]

    @property
    def messages(self) -> tuple[Message]:
        return tuple(Message(type=m.type, text=m.text) for m in self._messages)

    def init_conversation(self):
        self._messages = [
            Message(type=MessageType.SYSTEM, text=self._system_prompt),
        ]
        self._save_settings_in_history()
        self._messages.append(Message(type=MessageType.USER, text=""))

    def _save_settings_in_history(self):
        settings_idx = -1

        if (
                len(self._messages) >= 2
                and self._messages[-2].type == MessageType.SETTINGS
                and self._messages[-1].type == MessageType.USER
                and self._messages[-1].text.strip() == ""
        ):
            settings_idx = -2

        elif (
                len(self._messages) < 1
                or self._messages[settings_idx].type != MessageType.SETTINGS
        ):
            self._messages.append(Message(type=MessageType.SETTINGS, text=""))

        self._messages[settings_idx].text = (
            self.get_cache_info() + "\n"
            + self.get_model_info() + "\n"
            + self.get_notes_info() + "\n"
            + self.get_reasoning_info() + "\n"
            + self.get_streaming_info() + "\n"
            + self.get_temperature_info() + "\n"
        )

    def get_model_info(self) -> str:
        if self._model is None:
            return f"Model: {self._provider}"

        return f"Model: {self._provider}/{self._model}"

    def get_reasoning_info(self) -> str:
        return "Reasoning: " + self._reasoning.value

    def get_streaming_info(self) -> str:
        return "Streaming: " + self._streaming.value

    def get_temperature_info(self) -> str:
        return f"Temperature: {self._temperature}"

    def get_cache_info(self) -> str:
        return f"Cache: {self._cache}"

    def get_notes_info(self) -> str:
        return f"Notes: {self._notes}"

    def clear(self):
        self._set_system_prompt(DEFAULT_SYSTEM_PROMPT)
        self.init_conversation()

    def filter_models_by_infix(
            self,
            infix: str,
    ) -> collections.abc.Sequence[str]:
        return sorted([m for m in self._models if infix in m])

    def filter_models_by_prefix(
            self,
            prefix: str,
    ) -> collections.abc.Sequence[str]:
        return sorted([m for m in self._models if m.startswith(prefix)])

    def set_cache(self, cache: str):
        cache_lower = cache.lower()

        if cache_lower == Cache.ON.value:
            self._cache = Cache.ON

        elif cache_lower == Cache.DEFAULT.value:
            self._cache = Cache.DEFAULT

        else:
            raise ValueError(f"Cache must be either {Cache.DEFAULT.value} or {Cache.ON.value}, got {cache!r}")

        self._save_settings_in_history()

    def get_cache(self) -> str:
        return self._cache.value

    def set_model(self, model: str):
        if model not in self._models and model not in self._ai_clients:
            raise ValueError(f"Unsupported model x: {model!r}")

        if "/" in model:
            provider, model = model.split("/", 1)
            self._provider = provider
            self._model = model

        else:
            self._provider = model
            self._model = None

        self._save_settings_in_history()

    def get_model(self) -> str:
        if self._model is None:
            return self._provider

        return f"{self._provider}/{self._model}"

    def set_notes(self, notes: str):
        notes_lower = notes.lower()

        if notes_lower == Notes.ON.value:
            self._notes = Notes.ON

        elif notes_lower == Notes.OFF.value:
            self._notes = Notes.OFF

        else:
            raise ValueError(f"Notes must be either {Notes.ON.value} or {Notes.OFF.value}, got {notes!r}")

        self._save_settings_in_history()

    def get_notes(self) -> str:
        return self._notes.value

    def set_reasoning(self, reasoning: str):
        reasoning_lower = reasoning.lower()

        if reasoning_lower == Reasoning.DEFAULT.value:
            self._reasoning = Reasoning.DEFAULT

        elif reasoning_lower == Reasoning.OFF.value:
            self._reasoning = Reasoning.OFF

        elif reasoning_lower == Reasoning.ON.value:
            self._reasoning = Reasoning.ON

        else:
            raise ValueError(
                f"Reasoning must be either {Reasoning.DEFAULT.value}, {Reasoning.ON.value}, or {Reasoning.OFF.value}; got {reasoning!r}"
            )

        self._save_settings_in_history()

    def get_reasoning(self) -> str:
        return self._reasoning.value

    def set_streaming(self, streaming: str):
        streaming_lower = streaming.lower()

        if streaming_lower == Streaming.ON.value:
            self._streaming = Streaming.ON

        elif streaming_lower == Streaming.OFF.value:
            self._streaming = Streaming.OFF

        else:
            raise ValueError(f"Streaming must be either {Streaming.ON.value} or {Streaming.OFF.value}, got {streaming!r}")

        self._save_settings_in_history()

    def get_streaming(self) -> str:
        return self._streaming.value

    def set_temperature(self, temperature: float):
        if temperature < 0.0 or temperature > 2.0 or not math.isfinite(temperature):
            raise ValueError(
                f"Temperature must be a number between 0.0 and 2.0, got {temperature!r}."
            )

        self._temperature = float(temperature)

        self._save_settings_in_history()

    def get_temperature(self) -> float:
        return self._temperature

    def conversation_to_str(self) -> str:
        block_types = {
            MessageType.SYSTEM: "System",
            MessageType.SETTINGS: "Settings",
            MessageType.USER: "User",
            MessageType.AI: "AI",
            MessageType.AI_REASONING: "AI Reasoning",
            MessageType.AI_STATUS: "AI Status",
        }

        beginning = []

        if self._notes == Notes.ON:
            notes = self.NOTES_HEADER

            for model in self._sorted_models:
                notes += " * " + model + "\n"

            beginning.append(notes[:-1])

        blocks = (
            beginning
            + [
                f"# === {block_types[msg.type]} ===\n\n{msg.text}\n"
                for msg in self._messages
            ]
        )

        return "\n\n".join(blocks)

    def ask(
            self,
            question: str,
            edit_func: collections.abc.Callable[[str], str]=(lambda conversation: conversation),
    ) -> typing.Iterator[str]:
        conv_text = self.conversation_to_str()

        if (
                len(self._messages) == 0
                or self._messages[-1].type != MessageType.USER
        ):
            conv_text += "\n# === User ===\n"

        conv_text += "\n" + question + "\n"
        conv_text = edit_func(conv_text).strip()

        if conv_text:
            messages = self._parse_text_blocks(conv_text)
            system_prompt, *subsequent_messages = messages

            self._set_system_prompt(system_prompt.text)

            yield from self._process_settings_blocks(subsequent_messages)

            has_user_messages = any(
                self._is_user_message(msg) for msg in subsequent_messages
            )

            if has_user_messages:
                self._messages = messages

                if (
                        len(subsequent_messages) != 0
                        and self._is_user_message(subsequent_messages[-1])
                ):
                    yield from self._fetch_completion()
            else:
                self.init_conversation()

    @classmethod
    def _parse_text_blocks(cls, text: str) -> typing.List[Message]:
        system_prompt_lines = []
        messages = []

        message_types = {
            "settings": MessageType.SETTINGS,
            "user": MessageType.USER,
            "ai reasoning": MessageType.AI_REASONING,
            "ai": MessageType.AI,
            "ai status": MessageType.AI_STATUS,
        }

        action = "skip"
        inside_code = False

        for line in text.splitlines():
            new_block_type = None

            if inside_code:
                if line.strip() == "```":
                    inside_code = False

            elif line.startswith("```"):
                # We only care about fenced code blocks for avoiding
                # accidentally detected block headers. Code blocks that are
                # nested inside various Markdown elements like indented list
                # items or block quotes are irrelevant in this case.
                inside_code = True

            else:
                block_header_match = cls.BLOCK_HEADER_RE.match(line)
                new_block_type = (
                    block_header_match[1].lower() if block_header_match else None
                )

            if new_block_type == "system":
                system_prompt_lines = []
                action = "append_system"

            elif new_block_type == "notes":
                action = "skip"

            elif new_block_type in message_types:
                action = "append"
                messages.append(
                    Message(type=message_types[new_block_type], text="")
                )

            elif new_block_type is not None:
                raise ValueError("Unknown block: " + block_header_match[1])

            elif action == "append_system":
                system_prompt_lines.append(line)

            elif action == "append":
                messages[-1].text += line + "\n"

            elif action == "skip":
                pass

        system_prompt = "\n".join(system_prompt_lines).strip()

        if system_prompt == "":
            system_prompt = DEFAULT_SYSTEM_PROMPT

        return (
            [Message(type=MessageType.SYSTEM, text=system_prompt)]
            + [Message(type=m.type, text=m.text.strip()) for m in messages]
        )

    def _process_settings_blocks(
            self,
            messages: collections.abc.Sequence[Message],
    ) -> typing.Iterator[str]:
        for msg in messages:
            if msg.type != MessageType.SETTINGS:
                continue

            for line in msg.text.splitlines():
                line = line.strip()
                parts = line.split(":", 1)

                if len(parts) != 2:
                    continue

                key, value = parts
                key_lower = key.strip().lower()
                value = value.strip()

                if key_lower == "cache":
                    self.set_cache(value)

                elif key_lower == "model":
                    self.set_model(value)

                    yield StatusStr(self.get_model_info() + "\n")

                elif key_lower == "notes":
                    self.set_notes(value)

                    yield StatusStr(self.get_notes_info() + "\n")

                elif key_lower == "reasoning":
                    self.set_reasoning(value)

                    yield StatusStr(self.get_reasoning_info() + "\n")

                elif key_lower == "streaming":
                    self.set_streaming(value)

                    yield StatusStr(self.get_streaming_info() + "\n")

                elif key_lower == "temperature":
                    self.set_temperature(float(value))

                    yield StatusStr(self.get_temperature_info() + "\n")

                else:
                    raise ValueError(f"Unknown setting: {key!r}")

    @staticmethod
    def _is_user_message(message: Message) -> bool:
        return message.type == MessageType.USER and message.text.strip() != ""

    def _fetch_completion(self) -> typing.Iterator[str]:
        yield StatusStr(f"Waiting for {self._provider}...")

        ai_client = self._ai_clients[self._provider]
        ai_client.set_cache_key(
            self._cache_key if self._cache == Cache.ON else None
        )

        reasoning = ""
        complete_reasoning = None
        reasoning_header_emitted = False
        had_reasoning_deltas = False

        response_text = ""
        complete_response_text = None
        text_header_emitted = False
        had_text_deltas = False

        conversation = [
            msg
            for msg in self._messages
            if msg.type in self.RELEVANT_MESSAGE_TYPES
        ]

        if self._streaming == Streaming.ON:
            texts = ai_client.respond_streaming(
                self._model,
                conversation,
                self._temperature,
                self._reasoning,
            )
        else:
            texts = ai_client.respond(
                self._model,
                conversation,
                self._temperature,
                self._reasoning,
            )

        status = []

        for response in texts:
            if response.is_status:
                status.append(response.text.strip())

                continue

            if response.is_reasoning:
                if response.is_delta:
                    reasoning += response.text
                    had_reasoning_deltas = True

                    if not reasoning_header_emitted:
                        reasoning_header_emitted = True
                        text_header_emitted = False

                        yield "\n\n# === AI Reasoning ===\n\n"

                    yield response.text
                else:
                    complete_reasoning = response.text

            elif response.is_delta:
                if not text_header_emitted:
                    reasoning_header_emitted = False
                    text_header_emitted = True

                    yield "\n\n# === AI ===\n\n"

                response_text += response.text
                had_text_deltas = True

                yield response.text

            else:
                complete_response_text = response.text

        if complete_reasoning is not None:
            reasoning = complete_reasoning

        if complete_response_text is not None:
            response_text = complete_response_text

        reasoning = reasoning.strip()

        if reasoning:
            self._messages.append(
                Message(type=MessageType.AI_REASONING, text=reasoning)
            )

        self._messages.append(
            Message(type=MessageType.AI, text=response_text)
        )

        if (not had_reasoning_deltas) and reasoning:
            if not reasoning_header_emitted:
                reasoning_header_emitted = True
                text_header_emitted = False

                yield "\n\n# === AI Reasoning ===\n\n"

            yield reasoning

        if (not had_text_deltas) and response_text:
            if not text_header_emitted:
                reasoning_header_emitted = False
                text_header_emitted = True

                yield "\n\n# === AI ===\n\n"

            yield response_text

        yield "\n"

        if len(status) > 0:
            status_text = "\n\n".join(status).strip()

            self._messages.append(
                Message(type=MessageType.AI_STATUS, text=status_text)
            )

            yield "\n# === AI Status ===\n\n" + status_text + "\n"


def apply_settings(messenger: AiMessenger, settings: typing.Dict[str, typing.Any]):
    methods = {
        "cache": (messenger.set_cache, messenger.get_cache_info),
        "model": (messenger.set_model, messenger.get_model_info),
        "notes": (messenger.set_notes, messenger.get_notes_info),
        "reasoning": (messenger.set_reasoning, messenger.get_reasoning_info),
        "streaming": (messenger.set_streaming, messenger.get_streaming_info),
        "temperature": (messenger.set_temperature, messenger.get_temperature_info),
    }

    for key, (setter, info_getter) in methods.items():
        try:
            setter(settings[key])

        except ValueError:
            pass

        info(info_getter())


def create_tmp_conv_file(dir: typing.Optional[str]=None, infix: str="") -> str:
    if infix != "":
        infix += "-"

    now = datetime.datetime.now()
    conv_file = tempfile.NamedTemporaryFile(
        prefix=now.strftime(f"ai-{infix}%Y-%m-%d-%H-%M-%S-"),
        dir=dir,
        suffix=".md",
        mode="w+",
        delete=False,
    )

    return conv_file.name


def cmd_interactive(
        messenger: AiMessenger,
        question_args: typing.List[str],
        editor: str,
) -> int:
    info(f"Using {editor!r} to edit conversations.")

    init_question = " ".join(question_args).strip()

    ai_cmd = AiCmd(editor, messenger)

    if len(init_question) > 0:
        ai_cmd.do_ask(init_question)

    ai_cmd.cmdloop()

    return 0


def cmd_stdio(messenger: AiMessenger, response_only: bool) -> int:
    conversation_in = (
        "\n".join(line.strip("\r\n") for line in sys.stdin.readlines()).strip()
    )
    continue_conversation(messenger, conversation_in)

    if response_only:
        ai_response = find_last_ai_response(messenger)
        print(ai_response.text)
    else:
        print(messenger.conversation_to_str())

    return 0


def cmd_replace(
        messenger: AiMessenger,
        edited_file_name_args: typing.List[str],
) -> int:
    edited_file_name = " ".join(edited_file_name_args).strip()

    if not edited_file_name:
        edited_file_name = "untitled"

    lines = (
        "\n".join(line.strip("\r\n") for line in sys.stdin.readlines()).strip()
    )
    conversation_in = REPLACE_PROMPT.format(
        FILE_NAME=edited_file_name,
        LINES=lines,
    )
    continue_conversation(messenger, conversation_in)
    ai_response = find_last_ai_response(messenger)

    if ai_response is None:
        print(messenger.conversation_to_str())

        return EXIT_CODE_REPLACE_FAIL

    ai_lines = ai_response.text.splitlines()
    begin_idx = None
    end_idx = None

    for idx, line in enumerate(ai_lines):
        line_stripped = line.strip()

        if begin_idx is None and line_stripped == "--- BEGIN REPLACEMENT ---":
            begin_idx = idx

        elif line_stripped == "--- END REPLACEMENT ---":
            end_idx = idx

    if begin_idx is None or end_idx is None or begin_idx >= end_idx:
        print(messenger.conversation_to_str())

        return EXIT_CODE_REPLACE_FAIL

    print("\n".join(ai_lines[begin_idx + 1:end_idx]))

    return 0


def continue_conversation(messenger: AiMessenger, conversation_in: str):
    generator = messenger.ask("", lambda conversation: conversation_in)

    if is_quiet:
        for _ in generator:
            pass

        return

    printer = WrappingPrinter()
    printer.set_width(WrappingPrinter.get_wrapping_width())

    for chunk in generator:
        printer.print(chunk, end="", file=sys.stderr)

    printer.print("", file=sys.stderr)


def find_last_ai_response(messenger: AiMessenger) -> typing.Optional[Message]:
    messages = messenger.messages

    for i in range(len(messages) - 1, -1, -1):
        if messages[i].type == MessageType.AI:
            return messages[i]

    return None


class AiCmd(cmd.Cmd):
    prompt = "AI> "

    def __init__(self, editor: str, ai_messenger: AiMessenger):
        super().__init__()

        self._export_conv_filename = None
        self._edit_conv_filename = None
        self._editor = editor
        self._ai_messenger = ai_messenger
        self._printer = WrappingPrinter()

    def cmdloop(self, *args, **kwargs):
        try:
            # The readline module is not available by default on Windows...
            import readline
            readline.set_completer_delims(" \t\n")

        except ImportError:
            pass

        return super().cmdloop(*args, **kwargs)

    def do_cache(self, arg):
        "Show or toggle prompt caching. (Some AI providers use implicit caching.)"

        arg = arg.strip()

        if arg:
            try:
                self._ai_messenger.set_cache(arg)

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_cache_info())

    def do_model(self, arg):
        "Show or set the model to be used."

        model = arg.strip()

        if model:
            try:
                self._ai_messenger.set_model(model)

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_model_info())

    def _print_error(self, msg):
        print(f"ERROR: {msg}")

    def complete_model(self, text, line, begidx, endidx):
        return self._ai_messenger.filter_models_by_prefix(text)

    def do_models(self, arg):
        "Show all available models. Optionally, filter model list by substring."

        arg = arg.strip()

        print(os.linesep.join(self._ai_messenger.filter_models_by_infix(arg)))

    def do_notes(self, arg):
        "Turn notes on or off."

        arg = arg.strip()

        if arg:
            try:
                self._ai_messenger.set_notes(arg)

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_notes_info())

    def complete_notes(self, text, line, begidx, endidx):
        options = [Notes.ON, Notes.OFF]

        return [o for o in options if o.value.startswith(text.strip())]

    def do_reasoning(self, arg):
        "Turn reasoning on or off, or use the default behavior of the model. (Ignored for some providers.)"

        arg = arg.strip()

        if arg:
            try:
                self._ai_messenger.set_reasoning(arg)

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_reasoning_info())

    def complete_reasoning(self, text, line, begidx, endidx):
        options = [Reasoning.DEFAULT, Reasoning.OFF, Reasoning.ON]

        return [o for o in options if o.value.startswith(text.strip())]

    def do_streaming(self, arg):
        "Turn streaming on or off."

        arg = arg.strip()

        if arg:
            try:
                self._ai_messenger.set_streaming(arg)

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_streaming_info())

    def complete_streaming(self, text, line, begidx, endidx):
        options = [Streaming.OFF, Streaming.ON]

        return [o for o in options if o.value.startswith(text.strip())]

    def do_temperature(self, arg):
        "Show or set the temperature to be used."

        arg = arg.strip()

        if arg:
            try:
                self._ai_messenger.set_temperature(float(arg))

            except ValueError as err:
                self._print_error(err)

        print(self._ai_messenger.get_temperature_info())

    def do_clear(self, arg):
        "Start a new conversation"

        self._ai_messenger.clear()
        self._edit_conv_filename = None

        print("Started new conversation.")

    def do_export(self, arg):
        "Save the conversation into a file. The optional argument is the name of the file; if not specified, then the default filename is used."

        filename = os.path.expanduser(arg.strip())
        need_overwrite_warning = True

        if not filename:
            need_overwrite_warning = not self._init_export_conv_file()
            filename = self._export_conv_filename

        if os.path.exists(filename) and need_overwrite_warning:
            prompt = f"{filename} already exists, overwrite? (y/n) "
            answer = ""

            while answer == "":
                answer = input(prompt).strip()

                if len(answer) > 0 and not answer.lower().startswith("y"):
                    print("OK, not overwriting.")

                    return

        text = self._ai_messenger.conversation_to_str()

        try:
            with open(filename, "w") as f:
                print(text, file=f)

            print(f"{filename} saved.")

        except Exception as err:
            self._print_error(f"error writing {filename}: {type(err)}: {err}")

            return

    def _init_export_conv_file(self) -> bool:
        if self._export_conv_filename is not None:
            return False

        self._export_conv_filename = create_tmp_conv_file(dir=HOME_DIR_NAME)

        return True

    def do_ask(self, arg):
        "Ask the AI."

        self._printer.set_width(WrappingPrinter.get_wrapping_width())

        try:
            response_chunks = self._ai_messenger.ask(
                arg.strip(),
                self._edit_conversation,
            )

            self._printer.print("")

            for chunk in response_chunks:
                self._printer.print(chunk, end="", flush=True)

            self._printer.print("")

        except ValueError as value_err:
            print("")
            self._print_error(value_err)

        except HttpError as http_err:
            print("")
            print(f"HTTP ERROR: {http_err.status} ({http_err.reason})")
            print("")
            print(f"{http_err.body}")

        except Exception as exc:
            print("")
            self._print_error(f"{type(exc)}: {exc}")

    def _edit_conversation(self, conversation: str) -> typing.Optional[str]:
        if self._edit_conv_filename is None:
            tmp_conv_file_ctx = tempfile.NamedTemporaryFile(
                prefix="ai-",
                suffix=".md",
                mode="w+",
                delete=False,
            )

            with tmp_conv_file_ctx as tmp_conv_file:
                self._edit_conv_filename = tmp_conv_file.name

        print(f"Editing {self._edit_conv_filename}...")

        with open(self._edit_conv_filename, "w") as f:
            f.write(conversation)

        print(f"Reading conversation from {self._edit_conv_filename}...")

        try:
            args = [self._editor, self._edit_conv_filename]

            if os.path.basename(self._editor).endswith("vim"):
                args.append("+")

            subprocess.run(args)

            with open(self._edit_conv_filename, "r") as f:
                return f.read()

        except Exception as e:
            self._print_error(f"editor error: {e}")

            return None

        finally:
            try:
                os.remove(self._edit_conv_filename)

            except:
                pass

    def do_EOF(self, arg):
        print("\nExiting.")
        return True

    def do_exit(self, arg):
        return self.do_EOF(arg)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
