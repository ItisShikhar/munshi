"""Warm the local models Munshi uses without blocking the settings window."""

import logging


def _warm_detector():
    from desktop_agent.application.snapshot_tools import warm_ui_element_detector

    warm_ui_element_detector()


def _warm_dekho(settings):
    from PIL import Image

    from desktop_agent.application.mobileclip2_icon_classifier import configured_icon_classifier

    classifier = configured_icon_classifier(settings)
    if classifier is not None:
        with Image.new("RGB", (32, 32)) as image:
            classifier.classify(image)


def _warm_readiness(model):
    from PIL import Image

    from desktop_agent.infrastructure.mobilenet_readiness import (
        MODEL_NAMES,
        MobileNetReadinessClassifier,
    )

    if model in MODEL_NAMES:
        with Image.new("RGB", (224, 224)) as image:
            MobileNetReadinessClassifier().classify(model, image)


def warm_local_models(settings, *, on_status=None):
    """Initialize enabled models independently so one failure cannot block the others."""

    def report(state, detail=""):
        if on_status is not None:
            try:
                on_status(state, detail)
            except RuntimeError:
                pass  # The settings window may have closed during shutdown.

    jobs = [("UI detector", _warm_detector), ("Icon model", lambda: _warm_dekho(settings))]
    if settings.launch_readiness_mode != "off" and settings.launch_readiness_classifier != "off":
        jobs.append(
            ("readiness classifier", lambda: _warm_readiness(settings.launch_readiness_classifier))
        )
    failed = []
    for name, job in jobs:
        report("loading", name)
        try:
            job()
        except Exception:
            failed.append(name)
            logging.getLogger(__name__).exception("%s warmup failed", name)
    report("failed" if failed else "ready", ", ".join(failed))
