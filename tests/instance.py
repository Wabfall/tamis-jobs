"""This instance's extension registry, for the tests and the browser scripts.

The core plus the packages that sit next to it (perso/, pro/) when they are
importable, registered the way `JOB_HUNTER_EXTENSIONS` would in production:
config.yml lists private boards, and the pages show the Pro buttons.
"""
from src import extensions

PACKAGES = ("job_hunter_perso", "tamis_jobs_pro")


def registry() -> extensions.Registry:
    built = extensions.Registry()
    for package in PACKAGES:
        try:
            module = __import__(package)
        except ImportError:
            continue
        module.register(built)
        built.loaded.append(module.NAME)
    return built


def install() -> None:
    """For a script run outside pytest: use this registry from now on."""
    extensions.reset(registry())
