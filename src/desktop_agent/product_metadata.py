"""Product links used by the application and its About page."""

AUTHOR_NAME = "Shikhar Srivastava"
LINKEDIN_URL = "https://www.linkedin.com/in/ItisShikhar"
GITHUB_PROFILE_URL = "https://github.com/ItisShikhar"

SOCIAL_LINKS = (
    ("LinkedIn", LINKEDIN_URL, "linkedin_logo", "simple_icons"),
    ("GitHub", GITHUB_PROFILE_URL, "github_logo", "simple_icons"),
    ("Hugging Face", "https://huggingface.co/shikhar-cs-eng", "huggingface", "simple_icons"),
    ("Website", "https://shikhar.dev", "globe", "lucide"),
)

DEKHO_MODEL_URL = "https://huggingface.co/shikhar-cs-eng/dekho-ui-clip"
READINESS_MODEL_URL = "https://huggingface.co/timm/mobilenetv4_conv_small.e2400_r224_in1k"
UI_TAG_MODEL_URL = "https://huggingface.co/swaynehales/uitag-yolo11s-ui-detect-v1"
INTENT_MODEL_URL = "https://huggingface.co/intfloat/multilingual-e5-small"

REPOSITORY_URL = "https://github.com/ItisShikhar/munshi"


def repository_links() -> tuple[str, str]:
    """Return the source and issue destinations, or empty strings if unset."""
    source = REPOSITORY_URL.strip().rstrip("/")
    return (source, f"{source}/issues/new") if source else ("", "")
