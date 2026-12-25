"""Choosing a model, saved models, and which tools the model gets."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from dalal.cli.commands.keyring import keep_key, open_system_keyring
from dalal.cli.commands.services import CUSTOM, Service, current_service, service_name, services
from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, Choice, Prompts, confirm
from dalal.core.messages import Message
from dalal.core.ports import ModelInfo, ProviderCompleted, ProviderError, Risk, ToolSpec
from dalal.providers import ModelProvider
from dalal.storage.config import (
    ConfigError,
    Settings,
    merge,
    read_config,
    read_profiles,
    save_user_config,
)
from dalal.storage.secrets import (
    Redactor,
    SecretStoreError,
    find_api_key,
    key_account,
    key_env_name,
    no_keyring,
)

_REGION = re.compile(r"[a-z]{2,8}(?:-[a-z0-9]+)+-\d+")
_REGIONS = (
    *("us-east-1", "us-east-2", "us-west-2", "ca-central-1", "sa-east-1"),
    *("eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1", "eu-north-1"),
    *("ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1", "ap-northeast-2"),
)
_MAX_TOKENS = 64_000
_TEST_SECONDS = 90
_NAME_LENGTH = 60
AUTO_WARNING = "In auto mode, commands can reach anything your account can."
_TEST_TOOL = ToolSpec(
    "ready", "Reports that the connection works.", {"type": "object", "properties": {}}, Risk.READ
)


# --- model and provider ---


async def choose_model(setup: Setup) -> None:
    ask = setup.prompts
    current = setup.current()
    before = current_service(current)
    service = await ask.select(
        "Provider",
        [Choice(s, s.name, s.hint) for s in services()],
        help="Which service runs your model?",
        default=before,
        search=True,
    )
    same = service == before
    changes: dict[str, Any] = {
        "provider": service.provider,
        "base_url": await _address(setup, service, current if same else Settings()),
        "api": await _azure_api(setup, current if same else Settings())
        if service.provider == "azure"
        else None,
        "api_key_env": current.api_key_env if same else None,
    }
    api_key = await _get_key(setup, service, changes)

    def client(model: str = "", max_tokens: int | None = None) -> ModelProvider:
        settings = merge(changes)
        return setup.make_provider(
            service.provider,
            model=model,
            api_key=api_key,
            base_url=settings.effective_base_url,
            max_tokens=max_tokens,
            api=settings.api,
        )

    models = await _list_models(setup, service, client())
    model = await _pick_model(setup, service, models, current.model if same else None)
    window = model.context_window
    if window is None:
        kept = current.context_window if same and current.model == model.id else None
        window = await _ask_window(ask, kept)
    changes |= {
        "model": model.id,
        "context_window": window,
        "max_tokens": min(model.max_output_tokens, _MAX_TOKENS)
        if model.max_output_tokens
        else None,
    }
    if await confirm(ask, "Send a short test message?", help="It costs a few tokens."):
        works = await _test(setup, client(model.id, changes["max_tokens"]), api_key)
        if not works and not await confirm(ask, "Save these settings anyway?", default=False):
            raise Cancelled
    name, profiles = await _profile_name(setup, merge(changes), first=current.provider is None)
    await setup.save(changes, f"Now using {model.id} on {service_name(merge(changes))}")
    profiles[name] = {k: v for k, v in changes.items() if v is not None}
    save_user_config(setup.config_path, {"profiles": profiles})
    if len(profiles) > 1:
        setup.note(f"Kept as {name}. In a chat, /model switches between your saved models.")


async def _address(setup: Setup, service: Service, current: Settings) -> str | None:
    """None means the provider's usual address."""
    if service.provider == "bedrock":
        return await _bedrock_address(setup, current)
    if service.provider == "azure":
        return await _web_address(
            setup,
            "Endpoint",
            help="Copy it from the Azure portal. Any address it shows for the resource works.",
            default=current.base_url or "",
            placeholder="https://my-resource.services.ai.azure.com",
        )
    if service.local or service is CUSTOM:
        return await _web_address(
            setup, "Server address", default=current.base_url or service.base_url or ""
        )
    # OpenAI's own address is the default, so there is nothing to store.
    usual = merge({"provider": service.provider}).effective_base_url
    return None if service.base_url == usual else service.base_url


async def _web_address(
    setup: Setup, title: str, *, default: str, help: str = "", placeholder: str = ""
) -> str:
    def tidy(answer: str) -> str:
        if "://" not in answer:
            here = re.match(r"(localhost|127\.|\[::1\])", answer)
            answer = f"{'http' if here else 'https'}://{answer}"
        parts = urlsplit(answer)
        return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")

    def problem(answer: str) -> str | None:
        try:
            merge({"provider": "azure", "base_url": tidy(answer)})
        except (ConfigError, ValueError):
            return "Enter an http or https address, without a user name."
        return None

    return tidy(
        await setup.prompts.text(
            title, help=help, default=default, placeholder=placeholder, check=problem
        )
    )


async def _azure_api(setup: Setup, current: Settings) -> str:
    return await setup.prompts.select(
        "Kind of model",
        [
            Choice("responses", "OpenAI", "GPT and the o series"),
            Choice("messages", "Claude", "needs a services.ai.azure.com endpoint"),
            Choice("chat", "Any other", "Mistral, DeepSeek, Grok, Llama and so on"),
        ],
        help="A deployment's name does not say which kind it is.",
        default=current.api,
    )


async def _bedrock_address(setup: Setup, current: Settings) -> str:
    used = re.search(r"bedrock-runtime\.([a-z0-9-]+)\.", current.base_url or "")
    usual = setup.env.get("AWS_REGION") or setup.env.get("AWS_DEFAULT_REGION") or ""
    default = used[1] if used else usual
    names = [*([default] if default and default not in _REGIONS else []), *_REGIONS]
    while True:
        region = await setup.prompts.select(
            "AWS region",
            [Choice(name, name) for name in names],
            default=default or None,
            search=True,
            other=str.lower,
        )
        if _REGION.fullmatch(region):
            suffix = ".cn" if region.startswith("cn-") else ""
            return f"https://bedrock-runtime.{region}.amazonaws.com{suffix}"
        setup.note(f"{region} is not a region name such as us-east-1.", "warning")


async def _get_key(setup: Setup, service: Service, changes: dict[str, Any]) -> str | None:
    if service.local:
        return None
    settings = merge(changes)
    name = key_env_name(settings) or service.key_env
    if name and setup.env.get(name, "").strip():
        if name != key_env_name(settings):
            changes["api_key_env"] = name
        setup.note(f"Using the API key in {name}.", glyph=setup.glyphs.tick)
        return setup.env[name].strip()

    await open_system_keyring(setup, settings, create=False)
    try:
        existing = find_api_key(settings, setup.env, setup.store)
    except SecretStoreError as exc:
        setup.note(str(exc), "warning")
        existing = None
    required = existing is None and service is not CUSTOM and not settings.key_optional
    if existing:
        placeholder = "keep the stored key"
    elif settings.key_optional:
        placeholder = "use AWS credentials"
    else:
        placeholder = "" if required else "none"
    typed = await setup.prompts.text(
        "API key",
        help=_key_help(setup),
        placeholder=placeholder,
        hidden=True,
        check=lambda answer: "This service needs a key." if required and not answer else None,
    )
    if not typed:
        return existing
    changes["api_key_env"] = None
    if setup.chat is not None:
        setup.chat.forget_reasoning()
    if not await keep_key(setup, settings, typed):
        if key_env_name(merge(changes)) is None:
            changes["api_key_env"] = name = service.key_env or "DALAL_API_KEY"
        _say_not_kept(setup, name)
    return typed


def _key_help(setup: Setup) -> str:
    if setup.keys_in_file or (setup.key_file.exists() and not setup.store.available()):
        return f"It goes to {setup.key_file.path}, which only your account can read."
    if setup.store.available():
        return "It goes to your system's keyring, encrypted."
    return "This system has no keyring. Next you can choose to save the key in a file."


def _say_not_kept(setup: Setup, name: str | None) -> None:
    setup.note("The key works only until you leave Dalal.", "warning")
    setup.note(no_keyring(name or ""))


async def ask_missing_key(setup: Setup, settings: Settings) -> None:
    """Ask for the key of a model that was set up before. Esc leaves it missing."""
    setup.note(f"No API key was found for {service_name(settings)}.", "warning")
    try:
        typed = await setup.prompts.text(
            "API key",
            help=_key_help(setup),
            hidden=True,
            placeholder="" if settings.is_official_server else "none",
            check=lambda answer: (
                None if answer or not settings.is_official_server else "This service needs a key."
            ),
        )
    except Cancelled:
        return
    if not typed:
        return
    if not await keep_key(setup, settings, typed):
        _say_not_kept(setup, key_env_name(settings))


async def _list_models(setup: Setup, service: Service, client: ModelProvider) -> list[ModelInfo]:
    try:
        with setup.busy(f"Asking {service.name} for its models"):
            return await client.list_models()
    except ProviderError as exc:
        setup.note(str(exc), "muted" if service.provider == "azure" else "warning")
        return []
    finally:
        await client.aclose()


async def _pick_model(
    setup: Setup, service: Service, models: list[ModelInfo], current: str | None
) -> ModelInfo:
    if not models:
        name = await setup.prompts.text(
            "Deployment name" if service.provider == "azure" else "Model id",
            default=current or "",
            check=lambda answer: None if answer else "Enter a name.",
        )
        return ModelInfo(name)
    return await setup.prompts.select(
        "Model",
        model_choices(models),
        help=f"{len(models)} available. Type to search, or enter any other id.",
        default=next((m for m in models if m.id == current), None),
        search=True,
        other=ModelInfo,
    )


def model_choices(models: list[ModelInfo]) -> list[Choice[ModelInfo]]:
    return [
        Choice(m, m.id, f"{m.context_window:,} tokens" if m.context_window else "") for m in models
    ]


async def _ask_window(ask: Prompts, current: int | None) -> int | None:
    def number(answer: str) -> str:
        """Accepts 128000, 128,000, 128k and 1m."""
        text = answer.lower().replace(",", "").replace("_", "").replace(" ", "")
        for suffix, zeros in (("k", "000"), ("m", "000000")):
            if text.endswith(suffix):
                text = text[:-1] + zeros
        return text

    def problem(answer: str) -> str | None:
        text = number(answer)
        good = not answer or (text.isdecimal() and int(text) > 0)
        return None if good else "Enter a number such as 128k, or nothing."

    answer = await ask.text(
        "Context window",
        help="How many tokens the model takes, such as 128k. Dalal uses it to make room in time.",
        default=str(current) if current else "",
        placeholder="" if current else "skip",
        check=problem,
    )
    return int(number(answer)) if answer else None


async def _test(setup: Setup, client: ModelProvider, api_key: str | None) -> bool:
    problem = await try_model(setup, client, api_key)
    if problem:
        setup.note(problem, "error", setup.glyphs.cross)
        return False
    setup.note("The model answered, and it accepts tools.", "primary", setup.glyphs.tick)
    return True


async def try_model(setup: Setup, client: ModelProvider, api_key: str | None) -> str:
    """Send one message with a tool attached, because the model has to accept tools.

    Returns what went wrong, or nothing. Closes the client.
    """
    redact = Redactor()
    redact.add(api_key)
    problem = "The model sent no answer."
    try:
        with setup.busy(f"Testing {client.model}"):
            async with asyncio.timeout(_TEST_SECONDS):
                stream = client.stream(
                    "This is a connection test.", [Message.user("Reply with: ready")], [_TEST_TOOL]
                )
                async for event in stream:
                    if isinstance(event, ProviderCompleted):
                        problem = ""
    except ProviderError as exc:
        problem = str(exc)
    except TimeoutError:
        problem = f"No answer within {_TEST_SECONDS} seconds."
    finally:
        await client.aclose()
    return redact(problem)


# --- saved models ---


def _same_model(a: Settings, b: Settings) -> bool:
    return (key_account(a), a.model, a.api) == (key_account(b), b.model, b.api)


def active_profile(profiles: Mapping[str, Settings], settings: Settings) -> str | None:
    """The saved model that these settings are using."""
    return next((name for name, p in profiles.items() if _same_model(p, settings)), None)


async def _profile_name(
    setup: Setup, chosen: Settings, *, first: bool
) -> tuple[str, dict[str, Any]]:
    """What to call the chosen model, and the models saved so far."""
    config = read_config(setup.config_path)
    raw: dict[str, Any] = dict(config.get("profiles") or {})
    earlier = merge(config)
    known = read_profiles(setup.config_path)

    def free(settings: Settings) -> str:
        name = service_name(settings)
        if name in raw:
            name = f"{name} {settings.model}"[:_NAME_LENGTH]
        start, number = name, 2
        while name in raw:
            name, number = f"{start} {number}", number + 1
        return name

    # From before there were saved models: do not lose the one that is replaced now.
    servers = {key_account(p) for p in [chosen, *known.values()]}
    if earlier.provider and earlier.model and key_account(earlier) not in servers:
        raw[free(earlier)] = {k: v for k, v in earlier.profile.items() if v is not None}

    suggested = active_profile(known, chosen) or free(chosen)
    if first:
        return suggested, raw

    def problem(name: str) -> str | None:
        good = name.isprintable() and 0 < len(name) <= _NAME_LENGTH
        return None if good else f"Use up to {_NAME_LENGTH} letters, digits and spaces."

    while True:
        name = await setup.prompts.text(
            "Save it as",
            help="A name to switch back to it with.",
            default=suggested,
            check=problem,
        )
        if (
            name == suggested
            or name not in raw
            or await confirm(setup.prompts, f"Replace {name}?", default=False)
        ):
            return name, raw


async def saved_models(setup: Setup) -> None:
    """Switch to a saved model, or forget one."""
    profiles = read_profiles(setup.config_path)
    choices: list[Choice[str | None]] = [
        Choice(c.value, c.label, c.hint) for c in profile_choices(profiles)
    ]
    choices.append(Choice(None, "Forget one of these"))
    active = active_profile(profiles, setup.current())
    name = await setup.prompts.select("Saved models", choices, default=active, search=True)
    if name is None:
        await remove_profile(setup)
    else:
        await setup.save(profiles[name].profile, f"Now using {name}")


async def remove_profile(setup: Setup) -> None:
    profiles = read_profiles(setup.config_path)
    name = await setup.prompts.select("Forget which one?", profile_choices(profiles))
    if await confirm(setup.prompts, f"Forget {name}?", default=False):
        raw = dict(read_config(setup.config_path)["profiles"])
        del raw[name]
        save_user_config(setup.config_path, {"profiles": raw or None})
        setup.note(f"Forgot {name}. Nothing changes in open chats.", "primary", setup.glyphs.tick)


def profile_choices(profiles: Mapping[str, Settings]) -> list[Choice[str]]:
    return [Choice(n, n, f"{p.model} on {service_name(p)}") for n, p in profiles.items()]


# --- tools ---


TOOLS: dict[str, str] = {
    "read_file": "read files",
    "write_file": "create and replace files",
    "edit_file": "change parts of files",
    "list_dir": "list folders",
    "search": "search in files",
    "shell": "run commands",
    "web_search": "search the web",
    "web_open": "read web pages",
    "web_look": "see what can be used on a page",
    "web_act": "click and type on a page",
    "scheduler": "plan tasks when you ask in words",
    "remember": "save something about you when you ask in words",
    "research": "start a research when you ask in words",
}
"""Built-in tools that can be turned off."""
TOOL_OPTIONS = {
    "off": "Turn one off for this chat: off shell",
    "on": "Turn one on for this chat: on shell",
    "choose": "Tick the ones that the model may use",
}


async def choose_tools(setup: Setup) -> None:
    off = setup.current().disabled_tools
    on = await setup.prompts.select_many(
        "Which built-in tools may the model use?",
        [Choice(name, name, text) for name, text in TOOLS.items()],
        help="Fewer tools cost fewer tokens. Commands such as /research work either way.",
        chosen=[name for name in TOOLS if name not in off],
    )
    gone = [name for name in TOOLS if name not in on]
    what = f"Turned off: {', '.join(gone)}" if gone else "All built-in tools are on"
    await setup.save({"disabled_tools": gone or None}, what)


TOKENS = {
    "normal": "all the advice on how to use the tools",
    "low": "shorter descriptions of the tools, so more mistakes are possible",
}


async def ask_tokens(setup: Setup) -> str:
    return await setup.prompts.select(
        "Token use",
        [Choice(name, name, text) for name, text in TOKENS.items()],
        help="How much every message tells the model about its tools.",
        default=setup.current().tokens,
    )
