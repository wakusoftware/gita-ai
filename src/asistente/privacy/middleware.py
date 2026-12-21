"""Aplicación de la seudonimización en todas las llamadas al modelo (11.2).

- `PseudonymizationMiddleware`: llamadas del agente (con herramientas). Seudonimiza el prompt
  de sistema y todos los mensajes; restaura texto y argumentos de herramientas en la
  respuesta, antes de la barrera, la aprobación y la ejecución.
- `PrivateChatModel`: envuelve un modelo para usos internos (resúmenes, tope de resultados),
  que no pasan por el middleware del agente.
"""

from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.config import get_config

from asistente.privacy.engine import PrivacyEngine, Vault


def current_thread() -> str | None:
    try:
        return get_config().get("configurable", {}).get("thread_id")
    except RuntimeError:
        return None


def _content(
    engine: PrivacyEngine, content: Any, vault: Vault, forward: bool, ner: bool = True
) -> Any:
    if forward:

        def fn(obj, v):
            return engine.pseudonymize_obj(obj, v, ner=ner)

    else:
        fn = engine.rehydrate_obj
    if isinstance(content, str):
        return fn(content, vault)
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                out.append({**block, "text": fn(block["text"], vault)})
            elif isinstance(block, str):
                out.append(fn(block, vault))
            else:
                out.append(block)
        return out
    return content


def pseudonymize_message(
    engine: PrivacyEngine, msg: BaseMessage, vault: Vault, ner: bool = True
) -> BaseMessage:
    update: dict[str, Any] = {"content": _content(engine, msg.content, vault, True, ner)}
    if isinstance(msg, AIMessage) and msg.tool_calls:
        update["tool_calls"] = [
            {**c, "args": engine.pseudonymize_obj(c["args"], vault)} for c in msg.tool_calls
        ]
    return msg.model_copy(update=update)


def strings_of(obj: Any) -> list[str]:
    """Todos los textos de un contenido o argumentos (para detectar antes de reemplazar)."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, list):
        return [s for x in obj for s in strings_of(x)]
    if isinstance(obj, dict):
        if obj.get("type") not in (None, "text") and "text" not in obj:
            return []
        return [s for v in obj.values() for s in strings_of(v)]
    return []


def message_strings(msg: BaseMessage) -> list[str]:
    out = strings_of(msg.content)
    if isinstance(msg, AIMessage):
        for c in msg.tool_calls:
            out += strings_of(c["args"])
    return out


async def apseudonymize_messages(
    engine: PrivacyEngine, messages: list[BaseMessage], vault: Vault
) -> list[BaseMessage]:
    """Detección en paralelo con el detector configurado (Qwen) y reemplazo determinista."""
    texts, public = [], []
    for m in messages:
        strings = message_strings(m)
        texts += strings
        from_web = isinstance(m, ToolMessage) and m.name in WEB_TOOLS
        public += [from_web] * len(strings)
    await engine.aregister(texts, vault, public)
    return [pseudonymize_message(engine, m, vault, ner=False) for m in messages]


def rehydrate_message(engine: PrivacyEngine, msg: BaseMessage, vault: Vault) -> BaseMessage:
    update: dict[str, Any] = {"content": _content(engine, msg.content, vault, False)}
    if isinstance(msg, AIMessage) and msg.tool_calls:
        update["tool_calls"] = [
            {**c, "args": engine.rehydrate_obj(c["args"], vault)} for c in msg.tool_calls
        ]
    return msg.model_copy(update=update)


# Resultados de la web pública (7.11): sus nombres nuevos se marcan como públicos.
WEB_TOOLS = {"buscar_web", "buscar_web_con_datos", "leer_pagina"}


class PseudonymizationMiddleware(AgentMiddleware):
    def __init__(self, engine: PrivacyEngine):
        super().__init__()
        self.engine = engine

    async def awrap_model_call(self, request: ModelRequest, handler):
        if not self.engine.enabled:
            return await handler(request)
        vault = self.engine.vault(current_thread())
        messages = await apseudonymize_messages(self.engine, list(request.messages), vault)
        overrides: dict[str, Any] = {"messages": messages}
        if request.system_message is not None:
            # El texto fijo del prompt no lleva datos personales: sin NER (evita falsos
            # positivos); lo variable (tableros, perfil) se cubre con las listas y reglas.
            overrides["system_message"] = pseudonymize_message(
                self.engine, request.system_message, vault, ner=False
            )
        response = await handler(request.override(**overrides))
        return _rehydrate_response(self.engine, response, vault)


def _rehydrate_response(engine: PrivacyEngine, response: Any, vault: Vault) -> Any:
    if isinstance(response, AIMessage):
        return rehydrate_message(engine, response, vault)
    if isinstance(response, ModelResponse):
        response.result = [
            rehydrate_message(engine, m, vault) if isinstance(m, AIMessage | ToolMessage) else m
            for m in response.result
        ]
    return response


class PrivateChatModel(BaseChatModel):
    """Modelo envuelto: lo que entra se seudonimiza y lo que sale se restaura."""

    inner: BaseChatModel
    engine: Any  # PrivacyEngine (Any para pydantic)

    @property
    def _llm_type(self) -> str:
        return f"private-{self.inner._llm_type}"

    def _prepare(self, messages: list[BaseMessage]) -> tuple[list[BaseMessage], Vault]:
        vault = self.engine.vault(current_thread())
        return [pseudonymize_message(self.engine, m, vault) for m in messages], vault

    def _wrap(self, result: AIMessage, vault: Vault) -> ChatResult:
        msg = rehydrate_message(self.engine, result, vault)
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if not self.engine.enabled:
            return ChatResult(generations=[ChatGeneration(message=self.inner.invoke(messages))])
        prepared, vault = self._prepare(messages)
        return self._wrap(self.inner.invoke(prepared, stop=stop, **kwargs), vault)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if not self.engine.enabled:
            msg = await self.inner.ainvoke(messages)
            return ChatResult(generations=[ChatGeneration(message=msg)])
        vault = self.engine.vault(current_thread())
        prepared = await apseudonymize_messages(self.engine, messages, vault)
        return self._wrap(await self.inner.ainvoke(prepared, stop=stop, **kwargs), vault)


def private_model(model: BaseChatModel, engine: PrivacyEngine) -> BaseChatModel:
    return PrivateChatModel(inner=model, engine=engine) if engine.enabled else model
