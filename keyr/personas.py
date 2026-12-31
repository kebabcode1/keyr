"""Typing personas shared by both front ends: built-in ones and the user's own."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from .settings import apply_settings
from .state import data_dir, read_json, write_json
from .typing_engine import TypingConfig

# What a persona controls. Everything else is the user's own setting and is
# kept when switching personas.
PERSONA_FIELDS = (
    "wpm",
    "typo_enabled",
    "typo_rate",
    "common_misspell_rate",
    "pause_scale",
    "scale_typos_with_speed",
    "burst_variance",
    "thinking_chance",
    "hunt_and_peck",
)

CUSTOM_NAME = "Custom"  # shown when settings match no persona
MAX_NAME_LENGTH = 32


@dataclass(frozen=True, slots=True)
class Persona:
    name: str
    description: str
    config: TypingConfig
    custom: bool = False


BUILTIN_PERSONAS: tuple[Persona, ...] = (
    Persona(
        "Natural",
        "Balanced everyday pace and realistic slips",
        TypingConfig(),
    ),
    Persona(
        "Sleepy Student",
        "Slow drift with long thinking pauses",
        TypingConfig(
            wpm=38.0,
            typo_rate=0.024,
            common_misspell_rate=0.26,
            pause_scale=1.55,
            scale_typos_with_speed=False,
            burst_variance=1.35,
            thinking_chance=0.14,
        ),
    ),
    Persona(
        "Essay Rush",
        "Fast bursts with more speed-driven slips",
        TypingConfig(
            wpm=92.0,
            typo_rate=0.022,
            common_misspell_rate=0.20,
            pause_scale=0.72,
            burst_variance=1.25,
            thinking_chance=0.035,
        ),
    ),
    Persona(
        "Clean Touch Typist",
        "Steady, confident rhythm with rare typos",
        TypingConfig(
            wpm=74.0,
            typo_rate=0.006,
            common_misspell_rate=0.05,
            pause_scale=0.90,
            burst_variance=0.72,
            thinking_chance=0.035,
        ),
    ),
    Persona(
        "Hunt & Peck",
        "Slower with extra pauses searching for keys",
        TypingConfig(
            wpm=29.0,
            typo_rate=0.022,
            common_misspell_rate=0.22,
            pause_scale=1.35,
            scale_typos_with_speed=False,
            burst_variance=1.20,
            thinking_chance=0.08,
            hunt_and_peck=True,
        ),
    ),
)


def default_personas_path() -> Path:
    return data_dir() / "personas.json"


def load_custom_personas(path: Path | None = None) -> list[Persona]:
    data = read_json(path or default_personas_path())
    personas: list[Persona] = []
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        config = TypingConfig()
        apply_settings(config, {k: entry[k] for k in PERSONA_FIELDS if k in entry})
        personas.append(Persona(entry["name"], "Your persona", config, custom=True))
    return personas


def _save_custom_personas(personas: list[Persona], path: Path | None) -> None:
    entries = [
        {"name": p.name, **{k: getattr(p.config, k) for k in PERSONA_FIELDS}} for p in personas
    ]
    if not write_json(path or default_personas_path(), entries):
        raise ValueError("Couldn't write the personas file.")


def all_personas(path: Path | None = None) -> list[Persona]:
    return [*BUILTIN_PERSONAS, *load_custom_personas(path)]


def find_persona(name: str, path: Path | None = None) -> Persona | None:
    return next((p for p in all_personas(path) if p.name == name), None)


def save_custom_persona(name: str, config: TypingConfig, path: Path | None = None) -> Persona:
    """Save ``config`` as a persona, replacing the user's own one of the same name.

    Raises ``ValueError`` with a message for the user if the name can't be used.
    """
    name = " ".join(name.split())
    if not name:
        raise ValueError("Enter a name.")
    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"Use at most {MAX_NAME_LENGTH} characters.")
    reserved = {CUSTOM_NAME.casefold(), *(p.name.casefold() for p in BUILTIN_PERSONAS)}
    if name.casefold() in reserved:
        raise ValueError(f"\"{name}\" is a built-in name.")
    persona = Persona(name, "Your persona", replace(config), custom=True)
    others = [p for p in load_custom_personas(path) if p.name.casefold() != name.casefold()]
    _save_custom_personas([*others, persona], path)
    return persona


def delete_custom_persona(name: str, path: Path | None = None) -> bool:
    personas = load_custom_personas(path)
    kept = [p for p in personas if p.name != name]
    if len(kept) == len(personas):
        return False
    _save_custom_personas(kept, path)
    return True


def apply_persona(config: TypingConfig, persona: Persona) -> TypingConfig:
    """Return ``config`` with the persona's feel and the user's own settings."""
    return replace(config, **{k: getattr(persona.config, k) for k in PERSONA_FIELDS})
