"""Free-tier LLM client (docs/ARCHITECTURE.md §8.0, A12).

One OpenAI-compatible chat-completions call, tried over a chain of (provider, model) pairs:
  * LLM_PROVIDERS=groq; each provider has <NAME>_BASE_URL, <NAME>_MODEL (a comma-separated list, tried
    in order) and <NAME>_API_KEY in .env. Keys are never logged.
  * Each agent starts its chain with a different model (LLM_NOTES_FIRST_MODEL, LLM_ASSISTANT_FIRST_MODEL),
    so the Note Agent and the assistant don't drain the same free per-minute quota (rev 6 review).
  * A per-process token budget per model (rolling 60 s, LLM_TPM_LIMIT x share) skips a model before the
    provider would answer HTTP 429. A request is checked with its FULL max_tokens: the provider counts the requested
    maximum against the per-minute limit (NOTEBOOK_DESIGN §11.10: 429s with only ~1,000 tokens actually used).
  * HTTP 429 / 5xx / timeouts / network errors / invalid JSON move to the next model; no retry loops.
    If everything fails the caller uses its deterministic fallback.
  * LLM_ENABLED=false (everyday development) and LLM_FORCE_FAIL=true (fault demo F5) fail fast.
  * LLM_CACHE=on (development and rehearsals only): data/llm_cache.sqlite, keyed by model and prompt.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import requests

from agents.mathtext import plain_reply, protect
from common.config import ROOT

TIMEOUT_S = 15


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    return value if value else default


def _flag(name: str, default: bool) -> bool:
    return _env(name, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Target:
    provider: str
    base_url: str
    model: str
    key: str = field(repr=False)


@dataclass
class Result:
    ok: bool
    data: dict | None = None
    model: str | None = None
    latency_s: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    attempts: list = field(default_factory=list)       # [(model, reason)]
    reason: str | None = None                          # why it failed overall
    retry_after: float | None = None                   # HTTP 429: seconds until the provider accepts again
    cached: bool = False

    @property
    def tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


def targets(first_model: str | None = None) -> list[Target]:
    """The configured chain, with `first_model` moved to the front if present."""
    chain = []
    for name in [p.strip() for p in _env("LLM_PROVIDERS", "groq").split(",") if p.strip()]:
        prefix = name.upper()
        base, key = _env(f"{prefix}_BASE_URL").rstrip("/"), _env(f"{prefix}_API_KEY")
        for model in [m.strip() for m in _env(f"{prefix}_MODEL").split(",") if m.strip()]:
            if base and key:
                chain.append(Target(name, base, model, key))
    if first_model:
        chain.sort(key=lambda t: t.model != first_model)      # stable: the rest keep their order
    return chain


class TokenBudget:
    """Rolling 60 s token count per model for this process."""

    def __init__(self, limit_per_min: int, ceiling: int | None = None) -> None:
        self.limit = limit_per_min
        self.ceiling = ceiling if ceiling is not None else limit_per_min     # the provider's own per-minute limit
        self.used: dict[str, deque] = {}
        self.lock = threading.Lock()

    def _window(self, model: str, now: float) -> deque:
        q = self.used.setdefault(model, deque())
        while q and now - q[0][0] > 60:
            q.popleft()
        return q

    def allows(self, model: str, estimate: int, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self.lock:
            used = sum(n for _, n in self._window(model, now))
            # A request larger than this process's share may still run alone (nothing used in the last minute):
            # live run 28 Oct, a consolidation (~5,000 with its max_tokens) never fitted a 4,800 share and waited forever.
            return used + estimate <= self.limit or (used == 0 and estimate <= self.ceiling)

    def record(self, model: str, tokens: int, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.lock:
            self._window(model, now).append((now, tokens))


DEFAULT_TEMPERATURE = 0.2


class Client:
    def __init__(self, agent: str, log=None, share: float | None = None) -> None:
        self.agent = agent
        self.log = log
        first = _env(f"LLM_{agent.upper()}_FIRST_MODEL") or None
        self.chain = targets(first)
        share = share if share is not None else float(_env(f"LLM_{agent.upper()}_TPM_SHARE", "1.0"))
        tpm = int(_env("LLM_TPM_LIMIT", "8000"))
        self.budget = TokenBudget(int(tpm * share), ceiling=tpm)
        self.enabled = _flag("LLM_ENABLED", False)
        self.force_fail = _flag("LLM_FORCE_FAIL", False)
        self.cache_path = ROOT / "data" / "llm_cache.sqlite" if _env("LLM_CACHE", "off").lower() == "on" else None
        self.blocked_until: dict[str, float] = {}      # model -> time; a daily limit can last ~20 minutes

    # ---------------------------------------------------------------- cache (development only)
    def _cache_get(self, key: str) -> Result | None:
        if self.cache_path is None or not self.cache_path.exists():
            return None
        with sqlite3.connect(self.cache_path) as c:
            row = c.execute("SELECT value FROM cache WHERE key = ?", (key,)).fetchone()
        return Result(**{**json.loads(row[0]), "cached": True}) if row else None

    def _cache_put(self, key: str, result: Result) -> None:
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.cache_path) as c:
            c.execute("CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, value TEXT)")
            c.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, json.dumps(result.__dict__)))

    # ---------------------------------------------------------------- the call
    @staticmethod
    def estimate(system: str, user: str, max_tokens: int) -> int:
        return (len(system) + len(user)) // 4 + max_tokens

    def complete_json(self, system: str, user: str, max_tokens: int = 1500, timeout_s: float = TIMEOUT_S,
                      wait_s: float = 0.0, first_only: bool = False, prefer: str | None = None,
                      temperature: float | None = None) -> Result:
        """wait_s: if every model is blocked only by this process's own token budget, wait up to this long for it
        to free up before giving up (M6b live finding: three lectures ending together exhausted it in one tick).
        first_only: try only the first model of the chain (consolidation waits for the strong model, §11.5).
        prefer: try this model first, then the rest of the chain in order (the live notes use their own model).
        temperature: None keeps the default (0.2, for writing); the transcript verifier uses 0 for repeatable verdicts."""
        if not self.enabled:
            return Result(False, reason="disabled")
        if self.force_fail:
            return Result(False, reason="forced_failure")
        if not self.chain:
            return Result(False, reason="no_provider_configured")
        chain = sorted(self.chain, key=lambda t: t.model != prefer) if prefer else self.chain
        chain = chain[:1] if first_only else chain
        parts = [system, user, max_tokens, [t.model for t in chain]] + ([temperature] if temperature is not None else [])
        key = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        estimate = self.estimate(system, user, max_tokens)
        deadline = time.time() + wait_s
        while wait_s > 0 and not any(self.budget.allows(t.model, estimate) for t in chain) \
                and time.time() < deadline:
            time.sleep(1.0)
        attempts = []
        for t in chain:
            if self.blocked_until.get(t.model, 0.0) > time.time():
                attempts.append((t.model, "provider_blocked"))
                continue
            if not self.budget.allows(t.model, estimate):
                attempts.append((t.model, "local_budget"))
                continue
            result = self._call(t, system, user, max_tokens, timeout_s, temperature)
            if result.ok:
                result.attempts = attempts
                self.budget.record(t.model, result.tokens or estimate)
                self._cache_put(key, result)
                if self.log:
                    self.log.info("llm_call", agent=self.agent, model=t.model, latency_s=result.latency_s,
                                  tokens=result.tokens, fallbacks=len(attempts))
                return result
            attempts.append((t.model, result.reason))
            if result.reason == "HTTP 429":
                self.budget.record(t.model, self.budget.limit)          # back off this model for a minute ...
                if result.retry_after and result.retry_after > 60:    # ... or as long as the provider says: the
                    self.blocked_until[t.model] = time.time() + result.retry_after   # daily limit (live run 28 Oct)
        if self.log:
            self.log.warn("llm_all_failed", agent=self.agent, attempts=attempts)
        return Result(False, attempts=attempts, reason="all_failed")

    @staticmethod
    def _call(t: Target, system: str, user: str, max_tokens: int, timeout_s: float,
              temperature: float | None = None) -> Result:
        body = {"model": t.model, "temperature": DEFAULT_TEMPERATURE if temperature is None else temperature,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if "gpt-oss" in t.model:
            body["reasoning_effort"] = "low"     # hidden reasoning tokens count against the quota
        started = time.perf_counter()
        try:
            r = requests.post(f"{t.base_url}/chat/completions", json=body, timeout=timeout_s,
                              headers={"Authorization": f"Bearer {t.key}"})
        except requests.RequestException as exc:
            return Result(False, reason=type(exc).__name__)
        latency = round(time.perf_counter() - started, 3)
        if r.status_code != 200:
            try:
                retry = float((getattr(r, "headers", None) or {}).get("retry-after") or 0) or None
            except (TypeError, ValueError):
                retry = None
            return Result(False, reason=f"HTTP {r.status_code}", latency_s=latency, retry_after=retry)
        try:
            payload = r.json()
            data = plain_reply(json.loads(protect(payload["choices"][0]["message"].get("content") or "")))
        except (ValueError, KeyError, IndexError, TypeError):
            return Result(False, reason="invalid_json", latency_s=latency)
        if not isinstance(data, dict):
            return Result(False, reason="invalid_json", latency_s=latency)
        usage = payload.get("usage") or {}
        return Result(True, data=data, model=t.model, latency_s=latency,
                      prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"))
