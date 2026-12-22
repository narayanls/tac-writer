"""
PDF proofreading AI assistant integration for TAC Writer.

The only entry point is request_pdf_review(). The assistant is restricted to
identifying errors in the author's text — it must never write new content.
This design complies with CNPq Portaria nº 2.664/2026, which requires that:
  (1) AI use must be declared, specifying the tool and its purpose;
  (2) AI-generated content must not be presented as human authorship;
  (3) the author remains fully responsible for the final content.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import weakref
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:  # só para as anotações de tipo; não roda em execução
    import requests

# pypdf e requests são importados sob demanda, dentro dos métodos que rodam
# na thread de trabalho (_extract_pdf_text e _perform_*_request). Importá-los
# aqui custava ~150 ms na abertura do app, para um recurso usado raramente.
# find_spec só verifica se o pacote existe, sem executá-lo.
PDF_AVAILABLE = find_spec("pypdf") is not None

import gi

gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib

from core import ai_models
from utils.i18n import _


class AiCancelled(Exception):
    """The user cancelled the review."""


class AiThinkingTooLong(Exception):
    """The model spent THINKING_LIMIT reasoning without starting to answer."""


class AiHttpError(RuntimeError):
    """The provider answered with an HTTP error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class AiJob:
    """State of one review. The worker thread writes it; the dialog reads it
    once per second to show progress."""

    def __init__(self) -> None:
        self.cancelled = False
        self.done = False
        self.stage = "reading"  # reading, waiting, thinking, receiving, overloaded
        self.model = ""
        self.chars = 0
        self.started = time.monotonic()
        self.last_signal = self.started  # any byte from the server
        self.last_text = self.started  # last piece of actual answer/reasoning
        self.thinking_since: Optional[float] = None
        self.retry_at = 0.0  # when the next try starts (stage "overloaded")
        self.retrying = False  # second request, asking for no reasoning

    def set_stage(self, stage: str) -> None:
        if stage != self.stage:
            self.stage = stage
            self.log(stage)

    def log(self, message: str) -> None:
        elapsed = int(time.monotonic() - self.started)
        model = f" [{self.model}]" if self.model else ""
        print(f"[IA] {elapsed}s{model} {message}", flush=True)


class WritingAiAssistant:
    """Coordinates PDF proofreading requests with an external AI service."""

    MARITACA_API_URL = "https://chat.maritaca.ai/api/chat/completions"

    # (conexão, silêncio) em segundos. O segundo valor conta só o tempo sem
    # receber NADA do servidor, não a duração total.
    REQUEST_TIMEOUT = (10, 300)
    # Alguns servidores mandam sinais periódicos só para manter a conexão, e o
    # limite acima nunca dispara. Este encerra se não chegar texto novo.
    STALL_TIMEOUT = 600
    # Tempo máximo raciocinando sem começar o relatório. As APIs não têm limite
    # por tempo, então o app interrompe e refaz o pedido sem raciocínio.
    THINKING_LIMIT = 180
    # Esperas (s) antes de tentar de novo quando o modelo está sobrecarregado.
    OVERLOAD_WAITS = (10, 30)

    # Complies with CNPq Portaria nº 2.664/2026: the AI is restricted to
    # identifying errors only — it must not rewrite the text or add content.
    # Authors remain fully responsible for the final work.
    _PDF_SYSTEM_PROMPT = (
        "You are an expert proofreader of academic texts in Portuguese. "
        "Your role is STRICTLY LIMITED to identifying and reporting errors — "
        "you must NEVER rewrite the text, suggest alternative phrasings that "
        "add new content, or alter the author's ideas and arguments in any way. "
        "Point out grammatical, orthographic, and semantic errors, words that "
        "are spelled correctly but do not fit the context, and excessive "
        "repetitions within short passages. "
        "For each issue found, indicate the original passage and briefly explain "
        "the problem, without replacing it with new authored text. "
        "At the end of your report, include a note that this AI tool was used "
        "exclusively for proofreading, so the author can fulfill the mandatory "
        "AI use disclosure required by CNPq Portaria nº 2.664/2026. "
        "Present all considerations in Brazilian Portuguese. "
        "Respond only with the proofreading report, without JSON."
    )

    def __init__(self, window, config):
        self._window_ref = weakref.ref(window)
        self.config = config
        self.logger = logging.getLogger(__name__)
        self._lock = threading.RLock()
        self._job: Optional[AiJob] = None

    def missing_configuration(self) -> List[str]:
        missing: List[str] = []
        provider = (self.config.get_ai_assistant_provider() or "").strip()
        if not provider:
            missing.append("provider")
            return missing
        api_key = (self.config.get_ai_api_key_for_provider(provider) or "").strip()
        if provider in {"gemini", "openrouter", "maritaca"} and not api_key:
            missing.append("api_key")
        return missing

    def handle_setting_changed(self) -> None:
        """Placeholder for future cache invalidation."""
        pass

    # ------------------------------------------------------------------ #
    # Public entry point                                                   #
    # ------------------------------------------------------------------ #

    @property
    def current_job(self) -> Optional[AiJob]:
        return self._job

    def cancel(self) -> None:
        """Give up on the current review. The worker thread notices at the next
        data received and closes the connection; its result is discarded."""
        with self._lock:
            job, self._job = self._job, None
        if job and not job.done:
            job.cancelled = True
            job.log("cancelado")

    def request_pdf_review(self, pdf_path: str) -> bool:
        """Read a PDF, extract its text, and send it for proofreading."""
        if not PDF_AVAILABLE:
            self._queue_toast(_("Biblioteca pypdf não instalada."))
            return False

        if not pdf_path or not os.path.exists(pdf_path):
            return False

        with self._lock:
            if self._job is not None:
                self._queue_toast(_("O assistente já está processando uma solicitação."))
                return False
            job = self._job = AiJob()

        worker = threading.Thread(
            target=self._process_pdf_thread,
            args=(pdf_path, job),
            daemon=True,
        )
        worker.start()
        return True

    # ------------------------------------------------------------------ #
    # PDF processing                                                       #
    # ------------------------------------------------------------------ #

    def _process_pdf_thread(self, pdf_path: str, job: AiJob) -> None:
        try:
            text_content = self._extract_pdf_text(pdf_path)
            messages = self._build_pdf_messages(text_content)
            config = self._load_configuration()
            job.model = config["model"]
            content = self._perform_request(config, messages, job)
            clean_reply = self._clean_response(content)
            job.log(f"concluído, {len(clean_reply)} caracteres")
            self._finish_job(job, self._display_pdf_result, clean_reply)
        except AiCancelled:
            pass
        except Exception as exc:  # pylint: disable=broad-except
            if not job.cancelled:
                self.logger.error("AI PDF review failed: %s", exc)
                self._finish_job(job, self._notify_pdf_error, str(exc))

    def _finish_job(self, job: AiJob, callback, text: str) -> None:
        def _deliver():
            with self._lock:
                if job.cancelled:
                    return False
                job.done = True
                if self._job is job:
                    self._job = None
            return callback(text)

        GLib.idle_add(_deliver)

    def _extract_pdf_text(self, pdf_path: str) -> str:
        text_content = ""
        try:
            from pypdf import PdfReader

            reader = PdfReader(pdf_path)
            for page in reader.pages:
                extracted = page.extract_text()
                if extracted:
                    text_content += extracted + "\n"
        except Exception as exc:
            raise RuntimeError(_("Erro ao ler PDF: {}").format(str(exc))) from exc

        if not text_content.strip():
            raise RuntimeError(
                _("Não foi possível extrair texto do PDF (pode ser uma imagem ou vazio).")
            )
        return text_content

    def _build_pdf_messages(self, text_content: str) -> List[Dict[str, str]]:
        user_prompt = (
            "Examine o texto abaixo e aponte os problemas encontrados, sem reescrever o texto. "
            "Verifique: ortografia, gramática e semântica; palavras que, mesmo escritas corretamente, "
            "não fazem sentido no contexto da frase; repetições excessivas de palavras em trechos "
            "curtos. Para cada problema, indique o trecho original e explique o erro. "
            "Não produza versões corrigidas — apenas aponte os problemas para que o autor faça "
            "as correções. "
            "O texto anexado pode ser um capítulo de um trabalho maior, caso encontre alguma "
            "referência a isso, não julgue o texto como faltante de informações "
            "informe que parece se tratar de uma capítulo avulso e que fará a análise dele."
            "Não avalie citações diretas, elas são seguidas de parentêses e ano da obra. \n\n"
            "--- INÍCIO DO TEXTO ---\n"
            f"{text_content}\n"
            "--- FIM DO TEXTO ---"
        )
        return [
            {"role": "system", "content": self._PDF_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

    # ------------------------------------------------------------------ #
    # Configuration                                                        #
    # ------------------------------------------------------------------ #

    def _load_configuration(self) -> Dict[str, str]:
        provider = (self.config.get_ai_assistant_provider() or "").strip()
        config = {
            "provider": provider,
            "model": (self.config.get_ai_assistant_model() or "").strip(),
            "api_key": (self.config.get_ai_api_key_for_provider(provider) or "").strip(),
            "openrouter_site_url": (self.config.get_openrouter_site_url() or "").strip(),
            "openrouter_site_name": (self.config.get_openrouter_site_name() or "").strip(),
        }
        if not config["provider"]:
            raise RuntimeError(
                _("Selecione um provedor de IA em Preferências ▸ Assistente de IA.")
            )
        if not config["model"]:
            config["model"] = self._automatic_model(provider, config["api_key"])
        return config

    def _automatic_model(self, provider: str, api_key: str) -> str:
        """Recommended model of the moment. Refreshes the provider's list when
        it is over a day old; without a connection, uses the saved one."""
        models = self.config.get_ai_model_list(provider)
        if self.config.ai_model_list_is_old(provider):
            try:
                models = ai_models.fetch_models(provider, api_key)
                GLib.idle_add(self._save_model_list, provider, models)
            except Exception as exc:  # pylint: disable=broad-except
                self.logger.warning("Could not refresh the model list: %s", exc)
        return ai_models.recommended_model(provider, models)

    def _save_model_list(self, provider: str, models: List[str]) -> bool:
        self.config.set_ai_model_list(provider, models)
        self.config.save()
        return False

    # ------------------------------------------------------------------ #
    # HTTP requests                                                        #
    # ------------------------------------------------------------------ #

    def _perform_request(
        self, config: Dict[str, str], messages: List[Dict[str, str]], job: AiJob
    ) -> str:
        provider = config["provider"]
        if provider == "gemini":
            return self._perform_gemini_request(config, messages, job)
        if provider == "openrouter":
            return self._perform_openrouter_request(config, messages, job)
        if provider == "maritaca":
            return self._perform_maritaca_request(config, messages, job)
        raise RuntimeError(
            _("Provider '{provider}' is not supported.").format(provider=provider)
        )

    def _post_with_retry(self, name: str, *args) -> str:
        """_post_stream, trying again while the service is overloaded (503).

        429 is not retried: if the daily quota is over, insisting is useless.
        """
        for wait in (*self.OVERLOAD_WAITS, None):
            try:
                return self._post_stream(name, *args)
            except AiHttpError as exc:
                if exc.status != 503 or wait is None:
                    raise
            self._wait_overload(args[3], wait)
        raise AssertionError("unreachable")

    @staticmethod
    def _wait_overload(job: AiJob, seconds: float) -> None:
        job.retry_at = time.monotonic() + seconds
        job.log(f"modelo sobrecarregado; nova tentativa em {seconds}s")
        job.set_stage("overloaded")
        while time.monotonic() < job.retry_at:
            if job.cancelled:
                raise AiCancelled()
            time.sleep(0.2)

    def _http_error(self, name: str, response: requests.Response,
                    job: AiJob, format_error) -> AiHttpError:
        """Clear message for the user; the technical detail goes to the terminal."""
        status = response.status_code
        job.log(f"HTTP {status}: {' '.join(response.text.split())[:500]}")
        if status == 503:
            message = _(
                "O serviço {name} está sobrecarregado no momento. Tente mais tarde ou use "
                "outro modelo em Preferências ▸ Assistente de IA."
            ).format(name=name)
        elif status == 429:
            message = _(
                "Limite de uso do serviço {name} atingido. Aguarde alguns minutos. Se "
                "continuar, a cota do dia pode ter acabado ou o modelo pode não "
                "estar incluído no seu plano: tente amanhã ou use outro modelo."
            ).format(name=name)
        elif status == 404 and name != "OpenRouter":
            # No OpenRouter, 404 também pode ser a política de privacidade da
            # conta, então lá a mensagem original é mais útil.
            message = _(
                "O modelo {model} não está mais disponível em {name}. Escolha "
                "outro em Preferências ▸ Assistente de IA."
            ).format(model=job.model, name=name)
        else:
            message = format_error(response)
        return AiHttpError(status, message)

    def _post_stream(
        self, name: str, url: str, headers: Dict[str, str],
        payload: Dict[str, Any], job: AiJob, format_error,
    ) -> str:
        """POST and read the answer as it is generated (SSE), updating the job.

        Also accepts a plain JSON answer, for servers that ignore streaming.
        """
        import requests  # sob demanda: roda na thread de trabalho

        now = time.monotonic()
        job.last_signal = job.last_text = now
        job.thinking_since = None
        job.chars = 0
        job.set_stage("waiting")
        pieces: List[str] = []
        raw: List[str] = []
        truncated = False
        try:
            with requests.post(
                url, headers=headers, json=payload,
                timeout=self.REQUEST_TIMEOUT, stream=True,
            ) as response:
                self._check_job(job)
                if response.status_code >= 400:
                    raise self._http_error(name, response, job, format_error)
                content_type = response.headers.get("Content-Type", "")
                is_sse = "text/event-stream" in content_type.lower()

                for text in self._iter_lines(response, job):
                    if not is_sse:
                        raw.append(text)
                        continue
                    # Linhas com ":" são sinais de "ainda estou aqui"
                    if not text.startswith("data:"):
                        continue
                    data = text[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(chunk, dict):
                        piece, cut = self._read_chunk(chunk, job)
                        if piece:
                            pieces.append(piece)
                        truncated = truncated or cut
        except requests.ConnectTimeout as exc:
            raise RuntimeError(
                _("Não foi possível conectar a {name}. Verifique a internet.").format(name=name)
            ) from exc
        except requests.RequestException as exc:
            if "timed out" in str(exc).lower():
                raise RuntimeError(self._stall_message(self.REQUEST_TIMEOUT[1])) from exc
            raise RuntimeError(
                _("Falha ao contatar {name}: {error}").format(name=name, error=exc)
            ) from exc

        if not is_sse:
            try:
                chunk = json.loads("\n".join(raw))
            except ValueError as exc:
                raise RuntimeError(
                    _("Provedor de IA retornou uma resposta JSON inválida.")
                ) from exc
            if isinstance(chunk, dict):
                piece, truncated = self._read_chunk(chunk, job)
                pieces.append(piece)

        content = "".join(pieces).strip()
        if not content:
            raise RuntimeError(_("O provedor de IA não retornou conteúdo utilizável."))
        if truncated:
            content += "\n\n" + _(
                "[Atenção: o modelo atingiu o limite de tamanho da resposta e "
                "este relatório está incompleto. Envie um trecho menor.]"
            )
        return content

    def _thinking_message(self) -> str:
        return _(
            "O modelo passou de {minutes} minutos raciocinando sem começar o "
            "relatório. Tente novamente, use outro modelo ou envie um texto menor."
        ).format(minutes=self.THINKING_LIMIT // 60)

    def _iter_lines(self, response: requests.Response, job: AiJob):
        """Yield decoded lines, checking the job on every byte received."""
        pending = b""
        for data in response.iter_content(chunk_size=None):
            job.last_signal = time.monotonic()
            self._check_job(job)
            *lines, pending = (pending + data).split(b"\n")
            for line in lines:
                yield line.decode("utf-8", errors="replace").rstrip("\r")
        if pending:
            yield pending.decode("utf-8", errors="replace")

    def _check_job(self, job: AiJob) -> None:
        if job.cancelled:
            raise AiCancelled()
        if (
            job.thinking_since is not None
            and not job.chars
            and time.monotonic() - job.thinking_since > self.THINKING_LIMIT
        ):
            raise AiThinkingTooLong()
        if time.monotonic() - job.last_text > self.STALL_TIMEOUT:
            raise RuntimeError(self._stall_message(self.STALL_TIMEOUT))

    @staticmethod
    def _stall_message(seconds: int) -> str:
        return _(
            "O modelo ficou {minutes} minutos sem responder. Tente novamente, "
            "use outro modelo ou envie um texto menor."
        ).format(minutes=seconds // 60)

    @staticmethod
    def _read_chunk(chunk: Dict[str, Any], job: AiJob) -> tuple:
        """Return (text, truncated) from a Gemini or OpenAI-style chunk."""
        error = chunk.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else error
            raise RuntimeError(
                _("O provedor de IA interrompeu a resposta: {detail}").format(detail=detail)
            )
        blocked = (chunk.get("promptFeedback") or {}).get("blockReason")
        if blocked:
            raise RuntimeError(
                _("O Gemini recusou o texto: {reason}").format(reason=blocked)
            )

        model = chunk.get("model") or chunk.get("modelVersion")
        if model:
            job.model = str(model)

        text, thinking, truncated = "", False, False
        for candidate in (chunk.get("candidates") or [])[:1]:  # Gemini
            for part in (candidate.get("content") or {}).get("parts") or []:
                if part.get("thought"):
                    thinking = True
                else:
                    text += part.get("text") or ""
            truncated = candidate.get("finishReason") == "MAX_TOKENS"
        for choice in (chunk.get("choices") or [])[:1]:  # OpenAI
            delta = choice.get("delta") or choice.get("message") or {}
            content = delta.get("content")
            if isinstance(content, list):
                content = "".join(
                    part.get("text") or "" for part in content if isinstance(part, dict)
                )
            text += content or ""
            thinking = bool(delta.get("reasoning") or delta.get("reasoning_content"))
            truncated = choice.get("finish_reason") == "length"

        if text:
            job.chars += len(text)
            job.last_text = time.monotonic()
            job.set_stage("receiving")
        elif thinking:
            job.last_text = time.monotonic()
            if job.thinking_since is None:
                job.thinking_since = job.last_text
            job.set_stage("thinking")
        return text, truncated

    def _perform_gemini_request(
        self, config: Dict[str, str], messages: List[Dict[str, str]], job: AiJob
    ) -> str:
        api_key = config.get("api_key", "").strip()
        if not api_key:
            raise RuntimeError(_("Configure a chave da API Gemini em Preferências."))

        model = config["model"]

        # Convert messages to Gemini format, extracting the system instruction.
        system_instruction = ""
        contents: List[Dict[str, Any]] = []
        for message in messages:
            role = message.get("role", "user")
            text = message.get("content", "")
            if not text:
                continue
            if role == "system" and not system_instruction:
                system_instruction = text
                continue
            mapped_role = "model" if role == "assistant" else "user"
            contents.append({"role": mapped_role, "parts": [{"text": text}]})
        if not contents:
            contents.append({"role": "user", "parts": [{"text": ""}]})

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
        payload: Dict[str, Any] = {"contents": contents}
        if system_instruction:
            payload["system_instruction"] = {"parts": [{"text": system_instruction}]}

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }

        def send() -> str:
            return self._post_with_retry(
                "Gemini", url, headers, payload, job, self._format_gemini_error
            )

        # Pouco raciocínio basta para apontar erros. Os modelos 2.5 não aceitam
        # thinkingLevel. includeThoughts permite ver que o modelo está ativo.
        if not model.startswith("gemini-2"):
            payload["generationConfig"] = {
                "thinkingConfig": {"thinkingLevel": "low", "includeThoughts": True}
            }
        try:
            try:
                return send()
            except AiHttpError as exc:
                # Modelo que não aceita essa configuração: envia sem ela.
                if exc.status != 400 or "thinking" not in str(exc).lower():
                    raise
                payload.pop("generationConfig", None)
                return send()
        except AiThinkingTooLong as exc:
            raise RuntimeError(self._thinking_message()) from exc

    def _format_gemini_error(self, response: requests.Response) -> str:
        detail = response.text.strip()
        try:
            detail = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            pass
        return _("Gemini responded with HTTP {status}: {detail}").format(
            status=response.status_code, detail=detail
        )

    def _perform_openrouter_request(
        self, config: Dict[str, str], messages: List[Dict[str, str]], job: AiJob
    ) -> str:
        api_key = config.get("api_key", "").strip()
        if not api_key:
            raise RuntimeError(_("Configure a chave da API OpenRouter em Preferências."))

        model = config["model"]

        # Normalise roles for the OpenAI-compatible endpoint.
        payload_messages = [
            {
                "role": m.get("role") if m.get("role") in {"system", "user", "assistant"} else "user",
                "content": m.get("content", ""),
            }
            for m in messages
            if isinstance(m.get("content"), str) and m.get("content")
        ]

        url = "https://openrouter.ai/api/v1/chat/completions"
        payload: Dict[str, Any] = {
            "model": model,
            "messages": payload_messages,
            "stream": True,
        }

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        site_url = config.get("openrouter_site_url")
        site_name = config.get("openrouter_site_name")
        if site_url:
            headers["HTTP-Referer"] = site_url
        if site_name:
            headers["X-Title"] = site_name

        def send(effort: str) -> str:
            payload["reasoning"] = {"effort": effort}
            return self._post_with_retry(
                "OpenRouter", url, headers, payload, job, self._format_openrouter_error
            )

        try:
            # Pouco raciocínio basta para apontar erros. Nem todo modelo
            # respeita o pedido, por isso existe o THINKING_LIMIT.
            return send("low")
        except AiThinkingTooLong:
            job.log("raciocínio longo demais; refazendo sem raciocínio")
            job.retrying = True
            job.model = model

        try:
            return send("none")
        except AiThinkingTooLong as exc:
            raise RuntimeError(self._thinking_message()) from exc
        except AiHttpError as exc:
            # Há modelos que não permitem desligar o raciocínio.
            if exc.status == 400:
                raise RuntimeError(self._thinking_message()) from exc
            raise

    def _perform_maritaca_request(
        self, config: Dict[str, str], messages: List[Dict[str, str]], job: AiJob
    ) -> str:
        """Maritaca AI (modelos Sabiá) — endpoint compatível com a API da OpenAI."""
        api_key = config.get("api_key", "").strip()
        if not api_key:
            raise RuntimeError(_("Configure a chave da API Maritaca em Preferências."))

        model = config["model"]

        payload_messages = [
            {
                "role": m.get("role") if m.get("role") in {"system", "user", "assistant"} else "user",
                "content": m.get("content", ""),
            }
            for m in messages
            if isinstance(m.get("content"), str) and m.get("content")
        ]

        payload: Dict[str, Any] = {
            "model": model,
            "messages": payload_messages,
            "stream": True,
        }
        reasons = ai_models.is_maritaca_s5(model)
        if reasons:
            # O padrão do S5 é o raciocínio máximo, e ele recusa (HTTP 400)
            # qualquer temperatura diferente da padrão.
            payload["reasoning_effort"] = "low"
        else:
            # Temperatura baixa: revisão deve ser objetiva, não criativa.
            payload["temperature"] = 0.3
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

        def send() -> str:
            return self._post_with_retry(
                "Maritaca", self.MARITACA_API_URL, headers, payload, job,
                self._format_maritaca_error,
            )

        try:
            try:
                return send()
            except AiThinkingTooLong:
                if not reasons:
                    raise
                job.log("raciocínio longo demais; refazendo sem raciocínio")
                job.retrying = True
                payload["reasoning_effort"] = "none"
                return send()
        except AiThinkingTooLong as exc:
            raise RuntimeError(self._thinking_message()) from exc

    def _format_maritaca_error(self, response: requests.Response) -> str:
        status = response.status_code
        message = response.text.strip() or _("Erro desconhecido.")
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            error_obj = data.get("error")
            if isinstance(error_obj, dict) and error_obj.get("message"):
                message = str(error_obj["message"])
            elif isinstance(error_obj, str) and error_obj:
                message = error_obj
            elif data.get("detail"):
                detail = data["detail"]
                message = detail if isinstance(detail, str) else str(detail)

        hints = {
            401: _("Verifique se a chave de API está correta."),
            402: _("Verifique o saldo de créditos da sua conta Maritaca."),
            429: _("Limite de requisições atingido; aguarde alguns instantes."),
        }
        hint = hints.get(status)
        text = _("Maritaca respondeu com HTTP {status}: {message}").format(
            status=status, message=message
        )
        return f"{text} {hint}" if hint else text

    # ------------------------------------------------------------------ #
    # Response helpers                                                     #
    # ------------------------------------------------------------------ #

    def _clean_response(self, raw_content: str) -> str:
        clean = (raw_content or "").strip()
        if clean.startswith("```"):
            lines = clean.splitlines()
            if len(lines) >= 2 and lines[-1].strip().startswith("```"):
                clean = "\n".join(lines[1:-1]).strip()
        return clean

    # ------------------------------------------------------------------ #
    # UI callbacks                                                         #
    # ------------------------------------------------------------------ #

    def _display_pdf_result(self, result_text: str) -> bool:
        window = self._window_ref()
        if window and hasattr(window, "show_ai_pdf_result_dialog"):
            window.show_ai_pdf_result_dialog(result_text)
        return False

    def _notify_pdf_error(self, error_msg: str) -> bool:
        """Notify the main window that PDF processing failed."""
        window = self._window_ref()
        if window and hasattr(window, "handle_ai_pdf_error"):
            window.handle_ai_pdf_error(error_msg)
        elif window:
            self._queue_toast(_("Erro IA: {}").format(error_msg))
        return False

    def _queue_toast(self, message: str) -> None:
        def _show_toast():
            window = self._window_ref()
            if window and hasattr(window, "toast_overlay"):
                toast = Adw.Toast(title=message)
                window.toast_overlay.add_toast(toast)
            return False

        GLib.idle_add(_show_toast)

    def _format_openrouter_error(self, response: requests.Response) -> str:
        status = response.status_code
        if status == 401:
            # O OpenRouter responde "Missing Authentication header" também
            # quando a chave é de outro serviço, o que confunde o usuário.
            return _(
                "O OpenRouter recusou a chave de API (HTTP 401). Verifique em "
                "Preferências ▸ Assistente de IA se a chave é do OpenRouter "
                "(começa com sk-or-)."
            )
        fallback = response.text.strip() or _("Erro desconhecido.")
        try:
            payload = response.json()
        except ValueError:
            return _("OpenRouter respondeu com HTTP {status}: {message}").format(
                status=status, message=fallback
            )

        error_obj = payload.get("error")
        if not isinstance(error_obj, dict):
            return _("OpenRouter respondeu com HTTP {status}: {message}").format(
                status=status, message=fallback
            )

        message = error_obj.get("message") or fallback
        metadata = error_obj.get("metadata", {})
        provider_name = metadata.get("provider_name")
        raw_detail = metadata.get("raw")
        details = []
        if provider_name:
            details.append(str(provider_name))
        if raw_detail:
            details.append(str(raw_detail))
        suffix = f" ({' | '.join(details)})" if details else ""
        return _("OpenRouter respondeu com HTTP {status}: {message}{detail}").format(
            status=status, message=message, detail=suffix
        )
