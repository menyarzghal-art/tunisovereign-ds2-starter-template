from django.apps import AppConfig


class TunisovereignCoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tunisovereign_core"

    def ready(self):
        from . import signals  # noqa: F401  (branche les signaux)
        from . import alerts_n8n  # noqa: F401  (membre D : alertes n8n)
        from . import agent_trigger  # noqa: F401  (run_agent sur CRITICAL)
