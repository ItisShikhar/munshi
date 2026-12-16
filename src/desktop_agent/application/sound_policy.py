"""Central policy for Munshi feedback sounds."""


class SoundPolicy:
    """Read current preferences whenever a feedback cue is requested."""

    def __init__(self, settings_provider):
        self._settings_provider = settings_provider

    def enabled(self, cue: str) -> bool:
        settings = self._settings_provider()
        return settings.sounds_enabled and (cue != "activation" or settings.activation_sound_enabled)
