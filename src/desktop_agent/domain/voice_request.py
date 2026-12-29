"""Data transfer values for one bounded voice-and-screen request."""

import re
from dataclasses import dataclass
from typing import Literal

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.domain.screen_capture import CapturedScreen


# Match a complete supported command in any UI language, regardless of the
# language selected for menus. The captured name must still resolve locally.
_ENGLISH_OPEN_VERBS = r"(?:open|launch|start)"
_OPEN_PATTERNS = (
    rf"{_ENGLISH_OPEN_VERBS} +(.+)",
    rf"(.+?) +{_ENGLISH_OPEN_VERBS}",
    r"(?:abre|abrir|abra) +(.+?)(?:,? por favor)?",
    r"(?:ouvre|ouvrir|ouvrez) +(.+?)(?:,? s['’]il vous plaît)?",
    r"(.+?)(?: +(?:ko|को))? +(?:kholna|khol do|kholiye|kholo|khol dena|khol|खोलना|खोल दो|खोलिए|खोलो|खोल देना|खोल)",
    r"(.+?)\s*を\s*(?:開く|開いてください|開いて|起動して|起動する)",
    r"(.+?)(?:을|를)?\s+(?:열어 주세요|열어주세요|열어 줘|열어줘|열어|열기|실행해 주세요|실행해 줘|실행해줘)",
    r"(.+?)(?:을|를)(?:열어주세요|열어줘|열어|열기|실행해줘)",
)
_SWITCH_PATTERNS = (
    r"(?:switch to|focus) +(.+)",
    r"(?:cambia a|cambiar a|cámbiate a|pon en primer plano) +(.+?)(?:,? por favor)?",
    r"(?:passe à|passer à|passe sur|bascule vers|basculer vers) +(.+?)(?:,? s['’]il vous plaît)?",
    r"(.+?) +(?:par switch karo|pe switch karo|par jao|pe jao|पर स्विच करो|पर जाओ|पर जाएँ)",
    r"(.+?)\s*に\s*(?:切り替えてください|切り替えて|切り替える)",
    r"(.+?)(?:으로|로)\s*(?:전환해 주세요|전환해주세요|전환해 줘|전환해줘|전환하기)",
)
_SCROLL_PHRASES = {
    "scroll_up": (
        "scroll up", "sube", "desplázate hacia arriba", "desplazar hacia arriba",
        "défile vers le haut", "défiler vers le haut", "fais défiler vers le haut",
        "upar scroll karo", "upar scroll", "ऊपर स्क्रॉल करो", "ऊपर स्क्रॉल करें",
        "上にスクロール", "上にスクロールして", "上にスクロールしてください",
        "위로 스크롤", "위로 스크롤해 줘", "위로 스크롤해줘", "위로 스크롤해 주세요",
    ),
    "scroll_down": (
        "scroll down", "baja", "desplázate hacia abajo", "desplazar hacia abajo",
        "défile vers le bas", "défiler vers le bas", "fais défiler vers le bas",
        "neeche scroll karo", "niche scroll karo", "neeche scroll", "नीचे स्क्रॉल करो", "नीचे स्क्रॉल करें",
        "下にスクロール", "下にスクロールして", "下にスクロールしてください",
        "아래로 스크롤", "아래로 스크롤해 줘", "아래로 스크롤해줘", "아래로 스크롤해 주세요",
    ),
}
_FOLDER_ALIASES = {
    "Desktop": ("desktop", "escritorio", "bureau", "डेस्कटॉप", "デスクトップ", "바탕 화면", "바탕화면"),
    "Documents": ("documents", "documentos", "दस्तावेज़", "दस्तावेज", "ドキュメント", "문서"),
    "Downloads": ("downloads", "descargas", "téléchargements", "डाउनलोड", "डाउनलोड्स", "ダウンロード", "다운로드"),
    "Music": ("music", "música", "musique", "संगीत", "ミュージック", "음악"),
    "Pictures": ("pictures", "imágenes", "images", "चित्र", "तस्वीरें", "ピクチャ", "사진"),
    "Videos": ("videos", "vídeos", "vidéos", "वीडियो", "ビデオ", "동영상", "비디오"),
}
_CLICK_PATTERNS = (
    r"(?:please +)?click +(?:on +)?(.+)",
    r"(?:haz clic en|pulsa|presiona) +(.+)",
    r"(?:clique sur|cliquez sur|cliquez|appuie sur) +(.+)",
    r"(.+?) +(?:par click karo|pe click karo|ko click karo|पर क्लिक करो|पर क्लिक करें|पर क्लिक कीजिए)",
    r"(.+?)\s*を\s*(?:クリックして|クリックしてください|クリック)",
    r"(.+?)(?:을|를)\s*(?:클릭해 주세요|클릭해주세요|클릭해 줘|클릭해줘|클릭)",
)
_COMPOUND_CLICK = re.compile(
    r"\b(?:and|then|after|before|if|unless|y|luego|después|et|puis|ensuite|aur|phir)\b"
    r"|और|फिर|その後|してから|그리고|그런 다음",
    re.IGNORECASE,
)


_UNSAFE_LAUNCH_CONTEXT = re.compile(
    r"\b(?:no|not|never|don't|don’t|without|how|whether|or|"
    r"nunca|jamás|sin|cómo|ni|ou|pas|jamais|sans|comment|"
    r"mat|nahi|nahin|nhi|na|bina|kaise|baad|pehle|if|when|unless|"
    r"settings|preferences|options|ajustes|preferencias|paramètres|préférences)\b"
    r"|मत|नहीं|बिना|कैसे|बाद में|पहले|सेटिंग्स"
    r"|ない|なけれ|ずに|方法|なら|たら|または|設定"
    r"|말고|마세요|말아|않|안\s|방법|어떻게|거나|다음에|전에|설정",
    re.IGNORECASE,
)


def is_single_launch_context(text: str) -> bool:
    """Reject explicit questions, negation, and multi-step context outside the app name."""
    context = text.strip().rstrip(".!！。।").strip()
    return bool(context) and not (
        re.search(r'''[0-9/\\:;,.!?！？，。।"“”]''', context)
        or _COMPOUND_CLICK.search(context)
        or _UNSAFE_LAUNCH_CONTEXT.search(context)
    )


@dataclass(frozen=True, slots=True)
class LocalDesktopCommand:
    action: Literal["open_folder", "scroll_up", "scroll_down", "open_app", "choose_app", "switch_window"]
    application_reference: str | None = None
    choices: tuple[str, ...] = ()
    folder: str | None = None
    window_identity: tuple[int, int] | None = None


def _command_text(text: str) -> str:
    request = text.strip()
    if not request or len(request) > 200 or re.search(r'[\x00-\x1f?？]', request):
        return ""
    request = re.sub(r"^(?:please|por favor|कृपया) +", "", request, flags=re.IGNORECASE)
    request = re.sub(r" +please([.!]?)$", r"\1", request, flags=re.IGNORECASE)
    return " ".join(request.rstrip("!！。।").split())


def _command_name(request: str, patterns: tuple[str, ...]) -> str | None:
    for pattern in patterns:
        match = re.fullmatch(pattern, request, flags=re.IGNORECASE)
        if match:
            return match[1].strip()
    return None


def explicit_local_command(text: str, *, resolves_app=None, app_choices=None, resolves_window=None) -> LocalDesktopCommand | None:
    """Resolve only supported complete commands against trusted local names."""
    request = _command_text(text)
    if not request:
        return None
    phrase = request.removesuffix(".").casefold()
    for action, forms in _SCROLL_PHRASES.items():
        if phrase in forms:
            return LocalDesktopCommand(action)

    open_name = _command_name(request, _OPEN_PATTERNS) or _command_name(request.removesuffix("."), _OPEN_PATTERNS)
    if open_name:
        folder_name = re.sub(
            r"^(?:my|the|mis|mi|los|las|el|la|mes|les|le|mon|ma|mera|mere|मेरे|मेरी) +",
            "", open_name.removesuffix(".").casefold(),
        )
        folder_name = re.sub(r"^(?:carpeta|dossier) +(?:(?:de|des|du) +)?", "", folder_name)
        folder_name = re.sub(r" +(?:folder|carpeta|dossier|फ़ोल्डर|फोल्डर|폴더)$|フォルダー?$", "", folder_name).strip()
        for folder, aliases in _FOLDER_ALIASES.items():
            if folder_name in aliases:
                return LocalDesktopCommand("open_folder", folder=folder)
        if resolves_app is not None:
            for candidate in dict.fromkeys((open_name, open_name.removesuffix(".").rstrip())):
                if candidate and resolves_app(candidate):
                    return LocalDesktopCommand("open_app", candidate)
                choices = app_choices(candidate) if candidate and app_choices is not None else ()
                if choices:
                    return LocalDesktopCommand("choose_app", choices=choices)
        return None

    switch = _command_name(request, _SWITCH_PATTERNS) or _command_name(request.removesuffix("."), _SWITCH_PATTERNS)
    if switch and resolves_window is not None:
        for candidate in dict.fromkeys((switch, switch.removesuffix(".").rstrip())):
            if candidate and (identity := resolves_window(candidate)):
                return LocalDesktopCommand(
                    "switch_window", application_reference=candidate, window_identity=identity
                )
    return None


def explicit_click_label(text: str) -> str | None:
    """Return a literal control name for a single explicit click in a supported language."""
    request = _command_text(text)
    label = _command_name(request.removesuffix("."), _CLICK_PATTERNS)
    if label and len(label) <= 102:
        if label.startswith('"') and label.endswith('"') and label.count('"') == 2:
            return label[1:-1].strip() or None
        if not re.search(r'[".!]', label) and not _COMPOUND_CLICK.search(label):
            return label
    return None


@dataclass(frozen=True, slots=True)
class PointerWindowContext:
    point: tuple[int, int]
    identity: tuple[int, int]


@dataclass(frozen=True, slots=True)
class RequestTarget:
    foreground_identity: tuple[int, int] | None
    pointer_window: PointerWindowContext | None


@dataclass(frozen=True, slots=True)
class VoiceRequestProfile:
    """Non-secret settings captured at request preflight time."""

    model_id: str
    transcription_model: str
    provider: Provider = Provider.OPENROUTER
    transcription_provider: Provider | None = None
    audio_input_device: AudioInputDevice | None = None
    pointer_animation_enabled: bool = True
    use_native_cursor: bool = True
    screenshot_foreground_retry_count: int = 5
    foreground_identity: tuple[int, int] | None = None
    pointer_window: PointerWindowContext | None = None
    selected_region: tuple[int, int, int, int] | None = None
    selected_evidence: tuple[dict[str, object], tuple[CapturedScreen, ...]] | None = None


@dataclass(frozen=True, slots=True)
class VoiceAnswer:
    """Input text, answer, and diagnostics returned to the UI."""

    transcript: str
    answer: str
    diagnostics_directory: str | None = None
    visual_cursor_route: tuple[tuple[int, int], tuple[int, int]] | None = None
    input_mode: Literal["voice", "text"] = "voice"
    history_error: str | None = None
    failure_stage: str | None = None
    clarification_options: tuple[str, ...] = ()
    needs_clarification: bool = False
    screen_answer_style: ScreenAnswerStyle | None = None
