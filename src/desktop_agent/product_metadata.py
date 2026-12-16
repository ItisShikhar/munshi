"""Product links used by the application and its About page."""

SOCIAL_LINKS = (
    ("LinkedIn", "https://www.linkedin.com/in/ItisShikhar", "linkedin-logo", "simple-icons"),
    ("GitHub", "https://github.com/ItisShikhar", "github-logo", "simple-icons"),
    ("Hugging Face", "https://huggingface.co/shikhar-cs-eng", "huggingface", "simple-icons"),
    ("Website", "https://shikhar.dev", "globe", "lucide"),
)

DEKHO_MODEL_URL = "https://huggingface.co/shikhar-cs-eng/dekho-ui-clip"
READINESS_MODEL_URL = "https://huggingface.co/timm/mobilenetv4_conv_small.e2400_r224_in1k"
UI_TAG_MODEL_URL = "https://huggingface.co/swaynehales/uitag-yolo11s-ui-detect-v1"

# Set this to the public Munshi repository when it is available.
REPOSITORY_URL = ""


def repository_links() -> tuple[str, str]:
    """Return the source and issue destinations, or empty strings if unset."""
    source = REPOSITORY_URL.strip().rstrip("/")
    return (source, f"{source}/issues/new") if source else ("", "")
