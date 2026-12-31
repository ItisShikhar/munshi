"""Snapshot launchable Windows apps without exposing executable paths to the LLM."""

import json
import ntpath
import os
import re
import subprocess
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from time import perf_counter

from desktop_agent.infrastructure.paths import diagnostics_root_path


@dataclass(frozen=True, slots=True)
class ApplicationLaunchTarget:
    """Trusted local launch data for one installed app display name."""

    name: str
    launch_method: str
    launch_target: str
    destination: str = ""
    arguments: str = ""
    working_directory: str | None = None
    app_id: str = ""
    status: str = "resolved"

    @property
    def identity(self) -> tuple[str, ...]:
        if not self.destination:
            return ("app_id", self.app_id.casefold())
        return (
            "file",
            _windows_path_key(self.destination),
            self.arguments,
            _windows_path_key(self.working_directory or ""),
        )


@dataclass(frozen=True, slots=True)
class WindowsApplication:
    name: str
    aliases: tuple[str, ...]
    kind: str
    targets: tuple[ApplicationLaunchTarget, ...]


def _windows_path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


def _kind(target: ApplicationLaunchTarget) -> str:
    filename = ntpath.basename(target.destination).casefold()
    words = set(re.findall(r"[^\W_]+", f"{target.name} {filename}".casefold()))
    if words & {"uninstall", "uninstaller", "unins000", "uninst"}:
        return "uninstaller"
    if words & {"help", "documentation", "readme", "manual"}:
        return "help"
    if ntpath.splitext(filename)[1] in {
        ".chm",
        ".pdf",
        ".txt",
        ".doc",
        ".docx",
        ".rtf",
        ".htm",
        ".html",
        ".url",
        ".md",
    }:
        return "document"
    if words & {"developer", "powershell", "sdk", "compiler", "debugger"}:
        return "developer tool"
    return "app"


@contextmanager
def _com_apartment():
    import pythoncom

    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def _existing_destination(path: str) -> bool:
    try:
        return bool(ntpath.isabs(path) and Path(path).exists())
    except OSError:
        return False


def _read_shortcut(path: Path) -> ApplicationLaunchTarget:
    import pythoncom
    from pywintypes import com_error
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell

    entry = ApplicationLaunchTarget(path.stem, "shortcut", str(path), status="unresolved")
    try:
        shortcut = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLinkW,
        )
        shortcut.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path), 0)
        destination, _ = shortcut.GetPath(0)
        destination = os.path.expandvars(destination)
        entry = replace(
            entry,
            destination=destination,
            arguments=shortcut.GetArguments(),
            working_directory=os.path.expandvars(shortcut.GetWorkingDirectory()),
        )
    except (OSError, com_error):
        return entry
    try:
        properties = shortcut.QueryInterface(propsys.IID_IPropertyStore)
        app_id = properties.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        if isinstance(app_id, str):
            entry = replace(entry, app_id=app_id.strip())
    except com_error:
        pass
    return replace(entry, status="resolved" if _existing_destination(destination) else "unresolved")


def _registered_target(entry: ApplicationLaunchTarget, apps_folder) -> ApplicationLaunchTarget:
    from pywintypes import com_error

    try:
        item = apps_folder.ParseName(entry.app_id) if apps_folder is not None else None
    except com_error:
        return replace(entry, status="registration_unavailable")
    if item is None:
        return replace(entry, status="registration_unavailable")
    if "!" in entry.app_id:
        return entry
    try:
        path = item.Path or ""
        if ntpath.isabs(path) and path.lower().endswith(".lnk"):
            shortcut = _read_shortcut(Path(path))
            return replace(
                entry,
                destination=shortcut.destination,
                arguments=shortcut.arguments,
                working_directory=shortcut.working_directory,
                status=shortcut.status,
            )
        destination = item.ExtendedProperty("System.Link.TargetParsingPath")
        if isinstance(destination, str) and ntpath.isabs(destination):
            arguments = item.ExtendedProperty("System.Link.Arguments")
            destination = os.path.expandvars(destination)
            return replace(
                entry,
                destination=destination,
                arguments=arguments or "",
                status="resolved" if _existing_destination(destination) else "unresolved",
            )
    except com_error:
        # Some registered apps expose only a Shell identity.
        pass
    return entry


def _read_shell_entries(
    registered: list[ApplicationLaunchTarget],
    shortcuts: tuple[Path, ...],
    errors: list[str],
) -> list[ApplicationLaunchTarget]:
    from win32com.client import Dispatch

    links = [_read_shortcut(path) for path in shortcuts]
    apps_folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
    if apps_folder is None:
        errors.append("apps_folder_unavailable")
        return links + registered
    return links + [
        entry if "!" in entry.app_id else _registered_target(entry, apps_folder)
        for entry in registered
    ]


def _recheck_target(entry: ApplicationLaunchTarget) -> ApplicationLaunchTarget:
    from win32com.client import Dispatch

    if entry.launch_method == "shortcut":
        path = Path(entry.launch_target)
        if not path.is_file():
            return replace(entry, status="shortcut_missing")
        return _read_shortcut(path)
    apps_folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
    # Read current properties independently of the saved snapshot.
    return _registered_target(
        replace(entry, destination="", arguments="", working_directory=None), apps_folder
    )


class WindowsApplicationCatalog:
    """Enumerate Windows app entries once at startup and resolve names exactly."""

    REFRESH_QUERY_TIMEOUT_SECONDS = 20

    _POWERSHELL_QUERY = (
        "$startApps = @(); $errors = @(); "
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
        "try { $startApps = @(Get-StartApps -ErrorAction Stop | Select-Object Name, AppID) } "
        "catch { $errors += 'get_start_apps_failed' }; "
        "$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name; "
        "[pscustomobject]@{ start_apps = $startApps; "
        "errors = $errors; scanned_for_user = $user } "
        "| ConvertTo-Json -Depth 4 -Compress"
    )
    _GENERIC_NAME_PREFIXES = frozenset({"microsoft", "windows"})
    _AFTER_EFFECTS_NAMES = frozenset({
        "after effect", "after effects", "adobe after effect", "adobe after effects",
    })
    _PAINT_NAMES = frozenset({
        "paint", "ms paint", "ms-paint", "mspaint", "microsoft paint", "windows paint",
        "पेंट", "एमएस पेंट", "एम एस पेंट", "माइक्रोसॉफ्ट पेंट", "ペイント", "그림판",
    })
    _AFTER_EFFECTS_LABEL = re.compile(
        r"(?:adobe )?after effects(?: (?:cc|cs\d+|\d+(?:\.\d+)*|x64|64-bit|\(x64\)|\(64-bit\)))*"
    )
    _CHROME_NAMES = frozenset({"chrome", "google chrome"})
    _PAINT_APP_ID = "microsoft.paint_8wekyb3d8bbwe!app"

    def __init__(
        self,
        snapshot_path: Path | None = None,
        *,
        write_snapshot: bool = True,
        refresh_trigger: str = "startup",
        query_timeout_seconds: float = REFRESH_QUERY_TIMEOUT_SECONDS,
        discover: bool = True,
    ) -> None:
        self._snapshot_path = snapshot_path or (
            diagnostics_root_path() / "application-catalog.json"
        )
        self._refresh_trigger = refresh_trigger
        self._query_timeout_seconds = query_timeout_seconds
        self._applications: dict[str, WindowsApplication] = {}
        self._aliases: dict[str, set[str]] = defaultdict(set)
        self._launch_mentions: re.Pattern[str] | None = None
        self._unresolved: list[ApplicationLaunchTarget] = []
        self._start_app_count = 0
        self._start_menu_shortcut_count = 0
        self._catalog_errors: tuple[str, ...] = ()
        self._query_succeeded = False
        self._scanned_for_user: str | None = None
        self._query_duration_ms = 0
        self._query_exit_code: int | None = None
        self._shell_duration_ms = 0
        if discover:
            self._discover()
            if write_snapshot:
                self._write_snapshot()

    @property
    def application_names(self) -> tuple[str, ...]:
        """Return a unique display name for each launchable catalog entry."""
        return tuple(app.name for app in self._applications.values())

    @classmethod
    def load_snapshot(cls, snapshot_path: Path | None = None) -> "WindowsApplicationCatalog":
        """Restore a completed catalog for the current Windows account."""
        catalog = cls(snapshot_path, discover=False, refresh_trigger="cached")
        try:
            data = json.loads(catalog._snapshot_path.read_text(encoding="utf-8"))
            current_user = os.environ.get("USERNAME", "")
            current_domain = os.environ.get("USERDOMAIN", "")
            expected_user = f"{current_domain}\\{current_user}" if current_domain else current_user
            if (
                not expected_user
                or not isinstance(data, dict)
                or str(data.get("scanned_for_user", "")).casefold() != expected_user.casefold()
                or not data.get("refresh_published")
                or data.get("catalog_status") != "available"
            ):
                return catalog
            entries = []
            for app in data["launchable_applications"]:
                for item in app["targets"]:
                    target = ApplicationLaunchTarget(**item)
                    if (
                        not isinstance(target.name, str)
                        or not target.name.strip()
                        or target.launch_method not in {"shortcut", "start_app_id"}
                        or not isinstance(target.launch_target, str)
                        or not target.launch_target.strip()
                        or target.status != "resolved"
                    ):
                        return cls(snapshot_path, discover=False)
                    entries.append(target)
            catalog._build_index(entries)
            if not catalog.application_names:
                return cls(snapshot_path, discover=False)
            catalog._query_succeeded = True
            catalog._start_app_count = int(data["start_app_count"])
            catalog._start_menu_shortcut_count = int(data["start_menu_shortcut_count"])
            catalog._scanned_for_user = expected_user
            if not catalog.can_publish_refresh:
                return cls(snapshot_path, discover=False)
            return catalog
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return cls(snapshot_path, discover=False)

    @property
    def application_details(self) -> dict[str, dict[str, object]]:
        return {
            app.name: {"aliases": app.aliases, "kind": app.kind}
            for app in self._applications.values()
        }

    @property
    def can_publish_refresh(self) -> bool:
        """Avoid replacing a useful cache after a failed Start Apps query."""
        return self._catalog_status == "available"

    def write_snapshot(self, *, published: bool = True) -> None:
        """Persist this completed catalog as the latest diagnostic snapshot."""
        self._write_snapshot(published=published)

    @property
    def diagnostics_context(self) -> dict[str, object]:
        """Expose catalog quality without leaking app IDs or filesystem paths."""
        return {
            "application_catalog_status": self._catalog_status,
            "application_catalog_start_app_count": self._start_app_count,
            "application_catalog_shortcut_count": self._start_menu_shortcut_count,
            "application_catalog_query_duration_ms": self._query_duration_ms,
            "application_catalog_query_exit_code": self._query_exit_code,
            "application_catalog_shell_duration_ms": self._shell_duration_ms,
            "application_catalog_refresh_trigger": self._refresh_trigger,
            "application_catalog_unresolved_count": len(self._unresolved),
        }

    @property
    def _catalog_status(self) -> str:
        if not self._query_succeeded:
            return "degraded"
        # An empty Start Apps result is suspicious for an interactive Windows
        # account, and cannot support a reliable "not installed" conclusion.
        if self._start_app_count == 0:
            return "degraded"
        if self._catalog_errors:
            return "partial"
        return "available"

    def _product_matches(self, normalized: str) -> tuple[WindowsApplication, ...] | None:
        if normalized in self._CHROME_NAMES:
            matches = tuple(
                app for app in self._applications.values()
                if self._normalize_name(app.name) in self._CHROME_NAMES
                and any(ntpath.basename(target.destination).casefold() == "chrome.exe" for target in app.targets)
            )
            if matches:
                return matches
        """Resolve common spoken names using product identity and the installed catalog."""
        if normalized in self._PAINT_NAMES:
            return tuple(
                app for app in self._applications.values()
                if any(
                    target.app_id.casefold() == self._PAINT_APP_ID
                    or ntpath.basename(target.destination).casefold() == "mspaint.exe"
                    for target in app.targets
                )
            )
        if normalized in self._AFTER_EFFECTS_NAMES:
            return tuple(
                app for app in self._applications.values()
                if any(
                    self._AFTER_EFFECTS_LABEL.fullmatch(self._normalize_name(target.name))
                    and ntpath.basename(target.destination or target.app_id).casefold() == "afterfx.exe"
                    for target in app.targets
                )
            )
        return None

    def ambiguous_product_names(self, reference: str) -> tuple[str, ...]:
        matches = self._product_matches(self._normalize_name(reference))
        return tuple(app.name for app in matches) if matches and len(matches) > 1 else ()

    def find_launch_mention(self, text: str) -> tuple[str, str] | None:
        """Find one exact catalog name and return the text around that name."""
        if self._launch_mentions is None:
            names = self._aliases.keys() | self._PAINT_NAMES | self._AFTER_EFFECTS_NAMES | self._CHROME_NAMES
            alternatives = "|".join(re.escape(name) for name in sorted(names, key=lambda name: (-len(name), name)))
            # Japanese and Korean particles can adjoin the name without spaces.
            word = r"[^\W\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]"
            self._launch_mentions = re.compile(rf"(?<!{word})(?:{alternatives})(?!{word})")
        normalized = self._normalize_name(text)
        mentions = self._launch_mentions.finditer(normalized)
        match = next(mentions, None)
        if match is None or next(mentions, None) is not None:
            return None
        reference = match.group()
        if self.resolve_launch_name(reference) is None:
            return None
        return reference, f"{normalized[:match.start()]} {normalized[match.end():]}"

    def resolve_launch_name(self, application_name: str) -> WindowsApplication | None:
        """Match a complete display name or a known alias with a unique identity."""
        normalized = self._normalize_name(application_name)
        products = self._product_matches(normalized)
        if products is not None:
            return products[0] if len(products) == 1 else None
        matches = self._aliases.get(normalized, ())
        return self._applications[next(iter(matches))] if len(matches) == 1 else None

    def resolve(self, application_name: str) -> WindowsApplication | None:
        """Resolve an exact display name or an unambiguous Windows/Microsoft prefix alias."""
        normalized = self._normalize_name(application_name)
        products = self._product_matches(normalized)
        if products is not None:
            return products[0] if len(products) == 1 else None
        exact = self._applications.get(normalized)
        if exact is not None:
            return exact
        matches = self._aliases.get(normalized)
        if matches is not None:
            return self._applications[next(iter(matches))] if len(matches) == 1 else None
        requested_key = self._alias_key(normalized)
        if not requested_key:
            return None
        aliases = {
            app_key
            for key, app_keys in self._aliases.items()
            if self._alias_key(key) == requested_key
            for app_key in app_keys
        }
        return self._applications[next(iter(aliases))] if len(aliases) == 1 else None

    def has_ambiguous_name(self, application_name: str) -> bool:
        normalized = self._normalize_name(application_name)
        products = self._product_matches(normalized)
        if products is not None:
            return len(products) > 1
        if normalized in self._applications:
            return False
        key = self._alias_key(normalized)
        return bool(
            key
            and len(
                {
                    app_key
                    for alias, app_keys in self._aliases.items()
                    if self._alias_key(alias) == key
                    for app_key in app_keys
                }
            )
            > 1
        )

    @classmethod
    def _alias_key(cls, normalized_name: str) -> tuple[str, ...]:
        tokens = normalized_name.split()
        while tokens and tokens[0] in cls._GENERIC_NAME_PREFIXES:
            tokens.pop(0)
        return tuple(tokens)

    @staticmethod
    def _normalize_name(value: str) -> str:
        return " ".join(value.casefold().split())

    def _discover(self) -> None:
        (
            start_apps,
            errors,
            query_succeeded,
            scanned_for_user,
            query_duration_ms,
            query_exit_code,
        ) = self._query_windows_catalog(self._query_timeout_seconds)
        self._start_app_count = len(start_apps)
        self._catalog_errors = tuple(errors)
        self._query_succeeded = query_succeeded
        self._scanned_for_user = scanned_for_user
        self._query_duration_ms = query_duration_ms
        self._query_exit_code = query_exit_code
        registered = []
        for item in start_apps:
            name = item.get("Name")
            app_id = item.get("AppID")
            if (
                isinstance(name, str)
                and name.strip()
                and isinstance(app_id, str)
                and app_id.strip()
            ):
                registered.append(
                    ApplicationLaunchTarget(
                        name.strip(),
                        "start_app_id",
                        app_id.strip(),
                        app_id=app_id.strip(),
                    )
                )
        shortcuts = self._start_menu_shortcuts(errors)
        self._start_menu_shortcut_count = len(shortcuts)
        entries = registered
        if os.name == "nt":
            from pywintypes import com_error

            started = perf_counter()
            try:
                with _com_apartment():
                    entries = _read_shell_entries(registered, shortcuts, errors)
            except (OSError, com_error):
                errors.append("shell_catalog_query_failed")
            self._shell_duration_ms = round((perf_counter() - started) * 1000)
        self._catalog_errors = tuple(errors)
        self._build_index(entries)

    def _build_index(self, entries: list[ApplicationLaunchTarget]) -> None:
        groups: dict[tuple[str, ...], list[ApplicationLaunchTarget]] = defaultdict(list)
        identities_by_app_id: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        shortcut_identities: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
        for entry in entries:
            if entry.app_id and entry.destination and entry.status == "resolved":
                identities_by_app_id[entry.app_id.casefold()].add(entry.identity)
            if entry.launch_method == "shortcut" and entry.status == "resolved":
                shortcut_identities[entry.identity[:-1]].add(entry.identity)
        for entry in entries:
            if entry.status != "resolved":
                self._unresolved.append(entry)
                continue
            matching_identities = identities_by_app_id.get(entry.app_id.casefold(), ())
            identity = entry.identity
            if entry.destination and entry.working_directory is None:
                # AppsFolder exposes arguments but may omit the working directory.
                matching_identities = shortcut_identities.get(identity[:-1], ())
                if len(matching_identities) == 1:
                    identity = next(iter(matching_identities))
                elif len(matching_identities) > 1:
                    identity = ("app_id", entry.app_id.casefold())
            if not entry.destination and len(matching_identities) == 1:
                identity = next(iter(matching_identities))
            groups[identity].append(entry)

        by_name: dict[str, list[WindowsApplication]] = defaultdict(list)
        name_counts: dict[str, int] = defaultdict(int)
        for _identity, targets in sorted(groups.items()):
            # Registered display names take precedence over shortcut filenames.
            targets.sort(
                key=lambda entry: (
                    entry.launch_method != "start_app_id",
                    entry.name.casefold(),
                    entry.launch_target.casefold(),
                )
            )
            primary = targets[0]
            aliases = tuple(
                dict.fromkeys(
                    entry.name
                    for entry in targets
                    if entry.name.casefold() != primary.name.casefold()
                )
            )
            by_name[self._normalize_name(primary.name)].append(
                WindowsApplication(primary.name, aliases, _kind(primary), tuple(targets))
            )
            for name in {self._normalize_name(name) for name in (primary.name, *aliases)}:
                name_counts[name] += 1

        reserved_names = set(name_counts)
        for apps in by_name.values():
            for app in apps:
                name = app.name
                if name_counts[self._normalize_name(name)] > 1:
                    source = (
                        "registered app"
                        if app.targets[0].launch_method == "start_app_id"
                        else "Start menu shortcut"
                    )
                    label = f"{name} ({source})"
                    name = label
                    index = 2
                    while self._normalize_name(name) in reserved_names:
                        name = f"{label} {index}"
                        index += 1
                    reserved_names.add(self._normalize_name(name))
                    app = replace(app, name=name, aliases=(app.name, *app.aliases))
                key = self._normalize_name(name)
                self._applications[key] = app
                for alias in (app.name, *app.aliases):
                    self._aliases[self._normalize_name(alias)].add(key)
        self._applications = dict(sorted(self._applications.items()))
        self._launch_mentions = None

    @staticmethod
    def revalidate(entry: ApplicationLaunchTarget) -> str:
        """Check that the selected Shell ID or shortcut still resolves as cataloged."""
        from pywintypes import com_error

        try:
            with _com_apartment():
                current = _recheck_target(entry)
        except (OSError, com_error):
            return "shell_lookup_failed"
        if current.status != "resolved":
            return current.status
        if (
            entry.launch_method == "shortcut" or entry.destination
        ) and entry.identity != current.identity:
            return "target_changed"
        return "resolved"

    def _query_windows_catalog(
        self,
        timeout_seconds: float,
    ) -> tuple[
        list[dict[str, object]],
        list[str],
        bool,
        str | None,
        int,
        int | None,
    ]:
        if os.name != "nt":
            return [], ["not_windows"], False, None, 0, None
        started_at = perf_counter()
        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    self._POWERSHELL_QUERY,
                ],
                capture_output=True,
                check=False,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return (
                [],
                ["catalog_query_timeout"],
                False,
                None,
                round((perf_counter() - started_at) * 1000),
                None,
            )
        except OSError:
            return (
                [],
                ["catalog_process_start_failed"],
                False,
                None,
                round((perf_counter() - started_at) * 1000),
                None,
            )
        elapsed_ms = round((perf_counter() - started_at) * 1000)
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError:
            error = (
                "catalog_process_returned_no_json"
                if result.returncode
                else "catalog_response_invalid"
            )
            return [], [error], False, None, elapsed_ms, result.returncode
        if not isinstance(payload, dict):
            return [], ["catalog_response_invalid"], False, None, elapsed_ms, result.returncode
        start_apps = payload.get("start_apps", [])
        raw_errors = payload.get("errors", [])
        if isinstance(raw_errors, str):
            raw_errors = [raw_errors]
        errors = (
            [error for error in raw_errors if error == "get_start_apps_failed"]
            if isinstance(raw_errors, list)
            else ["catalog_errors_invalid"]
        )
        if result.returncode != 0:
            errors.append("catalog_process_returned_error")
        if isinstance(start_apps, dict):
            start_apps = [start_apps]
        return (
            [item for item in start_apps if isinstance(item, dict)]
            if isinstance(start_apps, list)
            else [],
            errors,
            True,
            (
                payload["scanned_for_user"]
                if isinstance(payload.get("scanned_for_user"), str)
                else None
            ),
            elapsed_ms,
            result.returncode,
        )

    @staticmethod
    def start_menu_roots() -> tuple[Path, ...]:
        """Return current-user and shared Start Menu program roots."""
        roots: list[Path] = []
        for variable in ("APPDATA", "PROGRAMDATA"):
            base = os.environ.get(variable)
            if base:
                root = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                if root.is_dir():
                    roots.append(root)
        return tuple(roots)

    @classmethod
    def _start_menu_shortcuts(cls, errors: list[str]) -> tuple[Path, ...]:
        shortcuts: list[Path] = []

        def scan_failed(_error: OSError) -> None:
            if "start_menu_scan_failed" not in errors:
                errors.append("start_menu_scan_failed")

        for root in cls.start_menu_roots():
            for parent, _folders, names in os.walk(root, onerror=scan_failed):
                shortcuts.extend(
                    Path(parent) / name
                    for name in names
                    if name.lower().endswith(".lnk") and len(name) > 4
                )
        return tuple(sorted(shortcuts, key=lambda path: str(path).casefold()))

    def _write_snapshot(self, *, published: bool = True) -> None:
        snapshot = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "refresh_trigger": self._refresh_trigger,
            "scanned_for_user": self._scanned_for_user,
            "catalog_status": self._catalog_status,
            "refresh_published": published,
            "catalog_errors": list(self._catalog_errors),
            "query_duration_ms": self._query_duration_ms,
            "query_exit_code": self._query_exit_code,
            "shell_duration_ms": self._shell_duration_ms,
            "start_app_count": self._start_app_count,
            "start_menu_shortcut_count": self._start_menu_shortcut_count,
            "launchable_applications": [
                {
                    **asdict(app),
                    "launch_method": app.targets[0].launch_method,
                    "sources": sorted(
                        {
                            "Get-StartApps"
                            if entry.launch_method == "start_app_id"
                            else "Start menu shortcut"
                            for entry in app.targets
                        }
                    ),
                }
                for app in self._applications.values()
            ],
            "unresolved_entries": [asdict(entry) for entry in self._unresolved],
        }
        try:
            path = self._snapshot_path
            if not published:
                path = path.with_name(f"{path.stem}-refresh{path.suffix}")
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = path.with_name(f"{path.name}.tmp")
            temporary_path.write_text(
                json.dumps(snapshot, ensure_ascii=True, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary_path.replace(path)
        except OSError:
            # A diagnostics write failure must not prevent Munshi from starting.
            pass
