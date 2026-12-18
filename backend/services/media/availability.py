"""MEDIA-WIZARD-01 step 2: which media types this instance can actually run.

A pipeline is available when ``MEDIA_DRY_RUN`` is on (every provider resolves to
the spend-free stub), or when every provider in its chain has its environment
variables set. Provider credentials come only from the environment today
(``get_provider(..., credential=None)``), so the environment is the truth.

The env var *names* are operator detail: only superusers see them. Their *values*
are never read into a response.
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional, TypedDict

from backend.services.media import orchestrator
from backend.services.media.providers import dry_run_enabled

# Credits charged per generated image (roadmap lock: Flux at 10 credits/image).
IMAGE_CREDITS = 10

GENERIC_REASON = "Not set up on this workspace"

# Every provider a pipeline can name → the env vars it needs. A test keeps this
# complete against orchestrator.PIPELINES and the cinematic DAG. Providers with no
# entry here are treated as unavailable (fail closed).
PROVIDER_ENV_KEYS: Dict[str, List[str]] = {
    "elevenlabs_tts": ["ELEVENLABS_API_KEY"],
    "elevenlabs_isolator": ["ELEVENLABS_API_KEY"],
    "elevenlabs_dub": ["ELEVENLABS_API_KEY"],
    "auphonic": ["AUPHONIC_API_KEY"],
    "heygen": ["HEYGEN_API_KEY"],
    "kling": ["KLING_API_KEY"],
    "veo": ["GOOGLE_VERTEX_PROJECT", "GOOGLE_VERTEX_ACCESS_TOKEN"],
    "sync": ["SYNC_API_KEY"],
    "ffmpeg": [],  # local binary, no credential
    "flux": ["BFL_API_KEY"],
}


class Availability(TypedDict):
    """One pipeline's availability, shaped for the caller's role."""

    available: bool
    reason: Optional[str]
    missing_env: Optional[List[str]]


def _pipeline_providers() -> Dict[str, List[str]]:
    """Provider chain per pipeline name, cinematic included (representative shape)."""
    chains = {name: [p for _, p in stages] for name, stages in orchestrator.PIPELINES.items()}
    sample = orchestrator._build_cinematic({"scenes": ["scene"], "script": "voiceover"})
    chains["cinematic"] = [s.provider for s in sample]
    return chains


def _missing_env(providers: List[str]) -> Optional[List[str]]:
    """Env var names the chain still needs, in order; None if a provider is unknown."""
    missing: List[str] = []
    for provider in providers:
        keys = PROVIDER_ENV_KEYS.get(provider)
        if keys is None:
            return None
        for key in keys:
            if not os.getenv(key, "").strip() and key not in missing:
                missing.append(key)
    return missing


def pipeline_availability(name: str) -> tuple[bool, List[str]]:
    """Return (available, missing env var names) for one pipeline.

    Unknown pipelines and unknown providers are unavailable.
    """
    providers = _pipeline_providers().get(name)
    if providers is None:
        return False, []
    if dry_run_enabled():
        return True, []
    missing = _missing_env(providers)
    if missing is None:
        return False, []
    return (not missing), missing


def is_available(name: str) -> bool:
    """True when this instance can run the named pipeline now."""
    return pipeline_availability(name)[0]


def availability_for(is_admin: bool) -> Dict[str, Availability]:
    """Availability of every pipeline, with the reason detail the role may see."""
    out: Dict[str, Availability] = {}
    for name in _pipeline_providers():
        ok, missing = pipeline_availability(name)
        if ok:
            out[name] = {"available": True, "reason": None, "missing_env": None}
        elif is_admin and missing:
            out[name] = {
                "available": False,
                "reason": f"{GENERIC_REASON}: needs {', '.join(missing)}",
                "missing_env": missing,
            }
        else:
            out[name] = {"available": False, "reason": GENERIC_REASON, "missing_env": None}
    return out
