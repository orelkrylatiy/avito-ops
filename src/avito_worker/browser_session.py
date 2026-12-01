"""Own the Work Chrome session lifecycle without bypassing its safety gates."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .guards import HumanRequired, ReconRequired, cdp_endpoint

_MESSENGER_URL = "https://www.avito.ru/profile/messenger"
_PROXY_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_CHROME_SESSION_ENV = (
    "HOME",
    "PATH",
    "DISPLAY",
    "XAUTHORITY",
    "WAYLAND_DISPLAY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_CURRENT_DESKTOP",
    "LANG",
    "LC_ALL",
)


@asynccontextmanager
async def local_cdp_playwright() -> AsyncIterator[Any]:
    """Start Playwright with proxy variables removed only for local CDP access."""
    previous = {key: os.environ.pop(key) for key in _PROXY_KEYS if key in os.environ}
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            yield playwright
    finally:
        os.environ.update(previous)


def chrome_command(
    executable: str,
    user_data_dir: str | Path,
    profile_directory: str,
    port: int,
    *,
    xvfb_run: str | None = None,
    env_executable: str | None = None,
) -> list[str]:
    """Build Chrome command; optionally isolate its display from desktop focus."""
    proxy_server = os.environ.get("AVITO_CHROME_PROXY_SERVER", "").strip()
    if proxy_server:
        proxy = urlparse(proxy_server)
        if (
            proxy.scheme != "socks5"
            or proxy.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not proxy.port
            or proxy.username
            or proxy.password
        ):
            raise HumanRequired(
                "AVITO_CHROME_PROXY_SERVER must be a loopback SOCKS5 endpoint without credentials."
            )
    chrome = [
        executable,
        f"--user-data-dir={Path(user_data_dir).expanduser()}",
        f"--profile-directory={profile_directory}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        _MESSENGER_URL,
    ]
    if proxy_server:
        chrome.insert(-1, f"--proxy-server={proxy_server}")
    if os.environ.get("AVITO_CHROME_NO_SANDBOX", "false").strip().lower() == "true":
        chrome.insert(1, "--no-sandbox")
    if xvfb_run:
        env_cmd = env_executable or shutil.which("env") or "/usr/bin/env"
        return [
            xvfb_run,
            "-a",
            "-s",
            "-screen 0 1280x900x24 -nolisten tcp",
            env_cmd,
            "AVITO_CHROME_ISOLATED_DISPLAY=1",
            *chrome,
        ]
    return chrome


def chrome_launch_command(
    executable: str,
    user_data_dir: str | Path,
    profile_directory: str,
    port: int,
    *,
    systemd_run: str | None,
    env_executable: str | None,
    session_env: dict[str, str] | None = None,
    unit_suffix: str | None = None,
    xvfb_run: str | None = None,
) -> tuple[list[str], bool]:
    """Build a persistent user-service launch when systemd is available.

    Chrome is given only the display/session environment it needs. In
    particular, Worker configuration and model/API secrets are not inherited.
    Non-systemd desktops retain the direct process fallback.
    """
    # Let Chrome restore the owner's existing session. Passing the inbox URL
    # on the command line can open a second Messenger tab on top of a restored
    # one; ensure_messenger_open navigates/creates the target tab after attach.
    chrome = chrome_command(
        executable, user_data_dir, profile_directory, port, xvfb_run=xvfb_run,
        env_executable=env_executable,
    )[:-1]
    if not systemd_run or not env_executable:
        return chrome, False
    environment = os.environ if session_env is None else session_env
    forwarded = [
        f"{key}={environment[key]}"
        for key in _CHROME_SESSION_ENV
        if key in environment and not (xvfb_run and key == "WAYLAND_DISPLAY")
    ]
    suffix = unit_suffix or str(os.getpid())
    unit = f"avito-work-chrome-{port}-{suffix}"
    return (
        [
            systemd_run,
            "--user",
            f"--unit={unit}",
            "--collect",
            "--property=Restart=no",
            "--property=KillMode=process",
            "--",
            env_executable,
            "-i",
            *forwarded,
            *chrome,
        ],
        True,
    )


async def _collapse_duplicate_messenger_pages(
    pages: list[Any], expected_account_name: str | None
) -> list[Any]:
    """Close only duplicate inbox-list tabs after an exact account check."""
    if len(pages) <= 1:
        return pages
    expected = " ".join((expected_account_name or "").split()).casefold()
    if not expected or any(
        urlparse(page.url).path.rstrip("/") != "/profile/messenger" for page in pages
    ):
        raise ReconRequired(
            "More than one Avito tab is open. Leave one Messenger inbox tab for the Worker."
        )
    matches = []
    for page in pages:
        try:
            matches.append(
                await page.evaluate(
                    """(expected) => {
                      const profile = [...document.querySelectorAll('[data-marker]')]
                        .find(el => el.getAttribute('data-marker') === 'osp-sidebar/tools/profile/name');
                      return !!profile && (profile.innerText || '').replace(/\\s+/g, ' ')
                        .trim().toLocaleLowerCase() === expected;
                    }""",
                    expected,
                )
            )
        except Exception:
            matches.append(False)
    if not all(matches):
        raise HumanRequired(
            "Duplicate Messenger tabs do not all match the configured seller account."
        )
    signatures = []
    for page in pages:
        try:
            signatures.append(
                await page.evaluate(
                    """() => JSON.stringify([...document.querySelectorAll('[data-marker^="channels-filters/option("]')]
                      .filter(el => el.getClientRects().length)
                      .map(el => {
                        const input = el.querySelector('input[type="checkbox"], input[type="radio"]');
                        return [(el.innerText || '').replace(/\\s+/g, ' ').trim(),
                          !!input?.checked, el.getAttribute('aria-pressed'),
                          el.getAttribute('aria-selected'), el.getAttribute('aria-checked')];
                      }).sort((a, b) => a[0].localeCompare(b[0])))"""
                )
            )
        except Exception:
            signatures.append(None)
    if not signatures[0] or len(set(signatures)) != 1:
        raise ReconRequired(
            "Duplicate Messenger tabs have different or unverified filter states."
        )
    try:
        active = [
            page
            for page in pages
            if await page.evaluate("document.visibilityState === 'visible'")
        ]
    except Exception:
        active = []
    # Some desktop sessions report multiple CDP tabs as visible/focused. If
    # that happens, preserve the first restored list tab deterministically.
    keep = active[0] if len(active) == 1 else pages[0]
    for page in pages:
        if page is not keep:
            await page.close()
    return [keep]


def _is_messenger_inbox_page(page: Any) -> bool:
    parsed = urlparse(page.url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"avito.ru", "www.avito.ru"}
        and parsed.path.rstrip("/") == "/profile/messenger"
    )


def _profile_path(user_data_dir: str | None) -> Path:
    if not user_data_dir:
        raise HumanRequired(
            "Set AVITO_CHROME_USER_DATA_DIR in the private local environment before launching Chrome."
        )
    path = Path(user_data_dir).expanduser().resolve()
    try:
        info = path.stat()
    except OSError:
        raise HumanRequired(
            "The configured Chrome profile directory is unavailable."
        ) from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise HumanRequired(
            "The configured Chrome profile must be a directory owned by this user."
        )
    return path


def _chrome_profile_directory_matches(
    user_data_dir: Path, requested: str, process_arguments: list[str]
) -> bool:
    explicit = [
        arg.split("=", 1)[1] for arg in process_arguments
        if arg.startswith("--profile-directory=")
    ]
    if explicit:
        return requested in explicit
    # Chrome omits this argument when launched with its default profile. Verify
    # Local State rather than assuming the profile from the user-data path.
    if requested != "Default":
        return False
    try:
        state = json.loads((user_data_dir / "Local State").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return state.get("profile", {}).get("last_used") == "Default"


def _running_chrome_uses_profile(
    profile: Path, cdp_port: int | None = None, profile_directory: str | None = None
) -> bool:
    proc_root = Path("/proc")
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return True
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw_args = entry.joinpath("cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        args = [arg.decode(errors="replace") for arg in raw_args if arg]
        joined = " ".join(args)
        if not any(token in joined.lower() for token in ("chrome", "chromium")):
            continue
        candidates: list[str] = []
        for index, arg in enumerate(args):
            if arg.startswith("--user-data-dir="):
                candidates.append(arg.split("=", 1)[1])
            elif arg == "--user-data-dir" and index + 1 < len(args):
                candidates.append(args[index + 1])
        # Some Work launchers expose a single combined argv[0] in /proc.
        for match in re.finditer(
            r"--user-data-dir=(?:'([^']+)'|\"([^\"]+)\"|(\S+))", joined
        ):
            candidates.append(
                next(value for value in match.groups() if value is not None)
            )
        for candidate in candidates:
            try:
                same_profile = Path(candidate).expanduser().resolve() == profile
                if not same_profile:
                    continue
                if cdp_port is None:
                    return True
                ports = [
                    arg.split("=", 1)[1]
                    for arg in args
                    if arg.startswith("--remote-debugging-port=")
                ]
                ports.extend(
                    match.group(1)
                    for match in re.finditer(r"--remote-debugging-port=(\d+)", joined)
                )
                if str(cdp_port) in ports:
                    if profile_directory is None:
                        return True
                    return _chrome_profile_directory_matches(profile, profile_directory, args)
            except OSError:
                continue
    return False


def _running_chrome_is_isolated(profile: Path, cdp_port: int) -> bool:
    """Verify Chrome is a child of our private xvfb-run wrapper."""
    proc_root = Path("/proc")
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return False
    port_arg = f"--remote-debugging-port={cdp_port}"
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            args = [part.decode(errors="replace") for part in entry.joinpath("cmdline").read_bytes().split(b"\0") if part]
            status = entry.joinpath("status").read_text(errors="replace")
        except OSError:
            continue
        joined = " ".join(args)
        if not args or "xvfb-run" in joined or "--type=" in joined:
            continue
        if port_arg not in joined or str(profile) not in joined:
            continue
        parent_match = re.search(r"(?m)^PPid:\s*(\d+)", status)
        if not parent_match:
            return False
        parent_pid = parent_match.group(1)
        try:
            parent_cmd = Path(f"/proc/{parent_pid}/cmdline").read_bytes().replace(b"\0", b" ")
            siblings = list(proc_root.iterdir())
        except OSError:
            return False
        if b"xvfb-run" not in parent_cmd or b"AVITO_CHROME_ISOLATED_DISPLAY=1" not in parent_cmd:
            return False
        for sibling in siblings:
            if not sibling.name.isdigit():
                continue
            try:
                sibling_status = sibling.joinpath("status").read_text(errors="replace")
                sibling_parent = re.search(r"(?m)^PPid:\s*(\d+)", sibling_status)
                sibling_cmd = sibling.joinpath("cmdline").read_bytes()
            except OSError:
                continue
            if (
                sibling_parent and sibling_parent.group(1) == parent_pid
                and sibling_cmd.split(b"\0", 1)[0].endswith(b"Xvfb")
            ):
                return True
        return False
    return False


def verify_configured_chrome_profile(
    user_data_dir: str | None, profile_directory: str | None, cdp_url: str
) -> None:
    """Fail closed unless the configured loopback CDP belongs to the profile."""
    profile = _profile_path(user_data_dir)
    port = urlparse(cdp_endpoint(cdp_url)).port
    if (
        not profile_directory
        or not port
        or not _running_chrome_uses_profile(profile, port, profile_directory)
    ):
        raise HumanRequired(
            "The configured CDP endpoint is not owned by the configured Chrome profile."
        )
    if (
        os.environ.get("AVITO_CHROME_ISOLATED_DISPLAY", "false").lower() == "true"
        and not _running_chrome_is_isolated(profile, port)
    ):
        raise HumanRequired(
            "The configured Work Chrome is not isolated from desktop focus."
        )


def _chrome_executable() -> str:
    configured = os.environ.get("AVITO_CHROME_EXECUTABLE", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.resolve())
        raise HumanRequired(
            "AVITO_CHROME_EXECUTABLE must point to an executable browser binary."
        )
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
    ):
        executable = shutil.which(name)
        if executable:
            return executable
    fallback = Path("/opt/google/chrome/chrome")
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    raise HumanRequired(
        "Chrome executable was not found; open the Work Chrome manually once."
    )


async def ensure_messenger_open(
    cdp_url: str,
    user_data_dir: str | None,
    profile_directory: str = "Default",
    expected_account_name: str | None = None,
) -> dict[str, object]:
    """Reuse the Work Chrome or launch it, then open only the Messenger inbox.

    The function never clicks a conversation, sends text or logs in. It may
    close duplicate Messenger-list tabs only after all match the expected
    account and expose the same filter state. Other ambiguous states stop.
    """
    endpoint = cdp_endpoint(cdp_url)
    parsed = urlparse(endpoint)
    port = parsed.port
    if not port:
        raise ValueError("The local CDP endpoint must include a port")

    launched = False
    profile = _profile_path(user_data_dir)
    isolated_display = (
        os.environ.get("AVITO_CHROME_ISOLATED_DISPLAY", "false").lower() == "true"
    )
    async with local_cdp_playwright() as playwright:
        from playwright.async_api import Error as PlaywrightError

        try:
            browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=5000)
        except PlaywrightError:
            if _running_chrome_uses_profile(profile):
                raise ReconRequired(
                    "The Work Chrome profile is already running but CDP is unavailable; "
                    "restart it with the configured Work launcher."
                ) from None
            command, systemd_managed = chrome_launch_command(
                _chrome_executable(),
                profile,
                profile_directory,
                port,
                systemd_run=shutil.which("systemd-run"),
                env_executable=shutil.which("env"),
                xvfb_run=(
                    shutil.which("xvfb-run")
                    if os.environ.get("AVITO_CHROME_ISOLATED_DISPLAY", "false").lower()
                    == "true"
                    else None
                ),
            )
            if (
                os.environ.get("AVITO_CHROME_ISOLATED_DISPLAY", "false").lower()
                == "true"
                and not shutil.which("xvfb-run")
            ):
                raise HumanRequired(
                    "Isolated browser display was requested but xvfb-run is unavailable."
                )
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                raise ReconRequired(
                    "Chrome could not be started with the configured profile."
                ) from None
            launched = True
            if systemd_managed:
                try:
                    launch_status = await asyncio.wait_for(process.wait(), timeout=10)
                except asyncio.TimeoutError:
                    raise ReconRequired(
                        "The user systemd launcher did not finish starting Chrome."
                    ) from None
                if launch_status != 0:
                    raise ReconRequired(
                        "The user systemd launcher could not start persistent Chrome."
                    )
            browser = None
            for _ in range(40):
                if not systemd_managed and process.returncode is not None:
                    raise ReconRequired(
                        "Chrome exited before its local CDP endpoint became ready."
                    ) from None
                await asyncio.sleep(0.5)
                try:
                    browser = await playwright.chromium.connect_over_cdp(
                        endpoint, timeout=1000
                    )
                    break
                except PlaywrightError:
                    continue
            if browser is None:
                raise ReconRequired(
                    f"Chrome was started (pid {process.pid}) but its local CDP endpoint did not become ready."
                ) from None

        if isolated_display and not _running_chrome_is_isolated(profile, port):
            raise HumanRequired(
                "The Work Chrome is still attached to the desktop and can steal focus. "
                "Close that dedicated Work Chrome once so it can relaunch under Xvfb."
            )

        try:
            if not _running_chrome_uses_profile(profile, port):
                raise HumanRequired(
                    "The configured CDP endpoint is not served by the configured Work Chrome profile."
                )
            pages = [page for context in browser.contexts for page in context.pages]
            messenger_pages = [
                page
                for page in pages
                if _is_messenger_inbox_page(page)
            ]
            messenger_pages = await _collapse_duplicate_messenger_pages(
                messenger_pages, expected_account_name
            )
            if messenger_pages:
                page = messenger_pages[0]
            elif browser.contexts:
                # Preserve other Avito tabs (for example a listing the owner
                # is reviewing). Give the worker its own inbox tab.
                page = await browser.contexts[0].new_page()
            else:
                raise ReconRequired("Chrome has no usable browser context.")

            current = urlparse(page.url)
            if (
                current.scheme != "https"
                or current.hostname != "www.avito.ru"
                or current.path != "/profile/messenger"
            ):
                await page.goto(
                    _MESSENGER_URL, wait_until="domcontentloaded", timeout=30000
                )
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
            final = urlparse(page.url)
            if final.hostname not in {"avito.ru", "www.avito.ru"}:
                raise ReconRequired(
                    "Avito redirected the browser outside its expected origin."
                )
            if re.match(r"^/(?:profile/login|registration)(?:/|$)", final.path):
                raise HumanRequired(
                    "Avito needs manual login in the visible Work Chrome."
                )
            if final.path.rstrip("/") != "/profile/messenger":
                raise ReconRequired(
                    "Avito did not open the expected Messenger inbox page."
                )
            await page.wait_for_timeout(500)
            messenger_pages = [
                candidate
                for context in browser.contexts
                for candidate in context.pages
                if _is_messenger_inbox_page(candidate)
            ]
            messenger_pages = await _collapse_duplicate_messenger_pages(
                messenger_pages, expected_account_name
            )
            if len(messenger_pages) != 1:
                raise ReconRequired(
                    "Chrome did not settle on exactly one Avito Messenger tab."
                )
            return {
                "status": "messenger_open",
                "launched_chrome": launched,
                "avito_tabs": 1,
                "path": "/profile/messenger",
                "clicked_conversations": False,
            }
        finally:
            await browser.close()
