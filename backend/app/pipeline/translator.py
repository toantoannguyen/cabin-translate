"""Stage 2: Multilingual Context-Aware Cabin Translator (Gemini Interactions API + Resilient Fallback)."""

from abc import ABC, abstractmethod
import asyncio
import logging
import time
from typing import Deque, Tuple

from app.config import DOMAIN_PRESETS, LANGUAGE_OPTIONS, SOURCE_LANGUAGE_OPTIONS
from app.schemas import DomainKey, PacingMode

logger = logging.getLogger(__name__)


def build_cabin_system_instruction(
    source_lang: str,
    target_lang: str,
    domain: DomainKey,
    pacing_mode: PacingMode,
    allow_long_passage: bool = False,
) -> str:
    src_name = SOURCE_LANGUAGE_OPTIONS.get(source_lang, source_lang)
    tgt_name = LANGUAGE_OPTIONS.get(target_lang, target_lang)
    domain_desc = DOMAIN_PRESETS.get(domain, DOMAIN_PRESETS["general"])

    if pacing_mode == "summary":
        style_rule = "SIÊU TÓM TẮT (ngắn 50%, chỉ giữ ý chính)."
    elif pacing_mode == "concise":
        style_rule = "CÔ ĐỌNG (bỏ từ đệm thừa để đọc nhanh)."
    else:
        style_rule = "Tự nhiên, văn nói lưu loát như thuyết minh viên."

    length_rule = (
        "Dịch đầy đủ toàn bộ đoạn văn bản được cung cấp, KHÔNG cắt bớt ý."
        if allow_long_passage
        else "CHỈ trả về bản dịch ngắn gọn để đọc TTS ngay, không giải thích, không ngoặc kép, không dịch lại câu ngữ cảnh."
    )

    return (
        f"Bạn là phiên dịch viên Cabin chuyên nghiệp dịch từ {src_name} sang {tgt_name}. "
        f"Chuyên ngành: {domain_desc} Phong cách: {style_rule} {length_rule} "
        f"Đầu ra BẮT BUỘC viết bằng {tgt_name} tự nhiên để đọc thành tiếng."
    )


class BaseTranslator(ABC):
    name: str = "base"

    @abstractmethod
    async def translate(
        self,
        source_text: str,
        context_pairs: Deque[Tuple[str, str]],
        domain: DomainKey = "general",
        pacing_mode: PacingMode = "normal",
        source_lang: str = "en",
        target_lang: str = "vi",
        max_output_tokens: int = 180,
    ) -> Tuple[str, float]:
        """Returns (translated_text, latency_ms)."""


class GeminiCabinTranslator(BaseTranslator):
    """Uses the official google-genai SDK (Interactions API) with low-latency Gemini models."""

    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite") -> None:
        from google import genai

        self.model = model
        self._client = genai.Client(api_key=api_key)
        self._fallback = FreeFallbackTranslator()
        self._cooldown_until = 0.0
        self.last_used_backend = "gemini"

    def warmup_sync(self) -> None:
        """Warm up TLS/HTTP connection to Gemini API at server startup to cut first-sentence delay."""
        try:
            self._client.interactions.create(
                model=self.model,
                input="Hello.",
                system_instruction="Translate to Vietnamese briefly.",
                generation_config={"temperature": 0.0, "max_output_tokens": 16},
                store=False,
            )
            logger.info("GeminiCabinTranslator connection warmed up!")
        except Exception as exc:
            logger.warning("Gemini warmup skipped (%s)", exc)

    def _translate_sync(
        self,
        source_text: str,
        context_pairs: Deque[Tuple[str, str]],
        domain: DomainKey,
        pacing_mode: PacingMode,
        source_lang: str,
        target_lang: str,
        max_output_tokens: int,
    ) -> Tuple[str, float]:
        t0 = time.perf_counter()
        allow_long = max_output_tokens > 220
        system_instruction = build_cabin_system_instruction(
            source_lang, target_lang, domain, pacing_mode, allow_long_passage=allow_long
        )

        if context_pairs:
            ctx_lines = "\n".join(
                f"{src} -> {tgt}" for src, tgt in list(context_pairs)[-2:]
            )
            prompt = f"Ngữ cảnh:\n{ctx_lines}\nDịch đoạn này:\n{source_text}"
        else:
            prompt = source_text

        interaction = self._client.interactions.create(
            model=self.model,
            input=prompt,
            system_instruction=system_instruction,
            generation_config={"temperature": 0.15, "max_output_tokens": max_output_tokens},
            store=False,
            timeout=5.0 if allow_long else 3.5,
        )
        out_text = (interaction.output_text or "").strip()
        out_text = out_text.strip('"\'`* ').replace("\n", " ")
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return out_text, latency_ms

    async def translate(
        self,
        source_text: str,
        context_pairs: Deque[Tuple[str, str]],
        domain: DomainKey = "general",
        pacing_mode: PacingMode = "normal",
        source_lang: str = "en",
        target_lang: str = "vi",
        max_output_tokens: int = 180,
    ) -> Tuple[str, float]:
        # Pass-through verbatim when source language == target language (0 ms!)
        if source_lang != "auto" and source_lang == target_lang:
            self.last_used_backend = "passthrough"
            return source_text.strip(), 0.0

        now = time.perf_counter()
        if now < self._cooldown_until:
            self.last_used_backend = "fallback-cooldown"
            return await self._fallback.translate(
                source_text, context_pairs, domain, pacing_mode, source_lang, target_lang, max_output_tokens
            )

        try:
            timeout_sec = 6.5 if max_output_tokens > 220 else 4.5
            out_text, mt_ms = await asyncio.wait_for(
                asyncio.to_thread(
                    self._translate_sync,
                    source_text,
                    context_pairs,
                    domain,
                    pacing_mode,
                    source_lang,
                    target_lang,
                    max_output_tokens,
                ),
                timeout=timeout_sec,
            )
            if not out_text.strip():
                raise ValueError("Gemini returned empty translation")
            self.last_used_backend = "gemini"
            return out_text, mt_ms
        except Exception as exc:
            is_rate_limit = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)
            if is_rate_limit:
                self._cooldown_until = time.perf_counter() + 15.0
                logger.warning("Gemini 429 rate-limit hit — using fast fallback for 15s.")
            else:
                logger.warning("Gemini translate timeout/error (%s) — using fast fallback.", exc)
            self.last_used_backend = "fallback"
            return await self._fallback.translate(
                source_text, context_pairs, domain, pacing_mode, source_lang, target_lang, max_output_tokens
            )


class FreeFallbackTranslator(BaseTranslator):
    """Zero-API-key async multilingual fallback translator."""

    name = "free-fallback"

    def __init__(self) -> None:
        import httpx

        self._http = httpx.AsyncClient(timeout=8.0)

    async def translate(
        self,
        source_text: str,
        context_pairs: Deque[Tuple[str, str]],
        domain: DomainKey = "general",
        pacing_mode: PacingMode = "normal",
        source_lang: str = "en",
        target_lang: str = "vi",
        max_output_tokens: int = 180,
    ) -> Tuple[str, float]:
        if source_lang != "auto" and source_lang == target_lang:
            return source_text.strip(), 0.0

        t0 = time.perf_counter()
        sl = "auto" if source_lang == "auto" else source_lang
        tl = "zh-CN" if target_lang == "zh" else target_lang
        out_text = ""
        try:
            resp = await self._http.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": source_text},
            )
            resp.raise_for_status()
            data = resp.json()
            out_text = "".join(part[0] for part in data[0] if part and part[0]).strip()
        except Exception as exc:
            logger.warning("Primary free translator failed (%s), trying MyMemory fallback.", exc)
            pair_sl = "en" if sl == "auto" else sl
            resp = await self._http.get(
                "https://api.mymemory.translated.net/get",
                params={"q": source_text, "langpair": f"{pair_sl}|{tl}"},
            )
            resp.raise_for_status()
            out_text = resp.json().get("responseData", {}).get("translatedText", "").strip()

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return out_text, latency_ms


def create_translator(api_key: str, model: str) -> BaseTranslator:
    if api_key and api_key.strip():
        try:
            logger.info("Initializing GeminiCabinTranslator with model '%s'", model)
            return GeminiCabinTranslator(api_key=api_key.strip(), model=model)
        except Exception as exc:
            logger.warning("Gemini init failed (%s), using FreeFallbackTranslator.", exc)
    else:
        logger.info("GEMINI_API_KEY not set — using FreeFallbackTranslator (zero-key mode).")
    return FreeFallbackTranslator()
