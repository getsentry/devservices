from __future__ import annotations

import argparse
import atexit
import getpass
import logging
import os
import platform
import signal
import sys
from importlib import metadata
from typing import Any
from typing import NoReturn

from sentry_sdk import VERSION as SENTRY_SDK_VERSION
from sentry_sdk import capture_exception
from sentry_sdk import flush
from sentry_sdk import init
from sentry_sdk import set_context
from sentry_sdk import set_tag
from sentry_sdk import set_user
from sentry_sdk.integrations.argv import ArgvIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.traces import start_span
from sentry_sdk.types import Event
from sentry_sdk.types import Hint

from devservices.commands import down
from devservices.commands import foreground
from devservices.commands import list_dependencies
from devservices.commands import list_services
from devservices.commands import logs
from devservices.commands import purge
from devservices.commands import reset
from devservices.commands import serve
from devservices.commands import status
from devservices.commands import toggle
from devservices.commands import up
from devservices.commands import update
from devservices.constants import LOGGER_NAME
from devservices.exceptions import DependencyCycleError
from devservices.exceptions import DockerComposeInstallationError
from devservices.exceptions import DockerDaemonNotRunningError
from devservices.exceptions import GitError
from devservices.exceptions import is_environment_error
from devservices.utils.console import Console
from devservices.utils.docker_compose import check_docker_compose_version
from devservices.utils.git import get_git_version
from devservices.utils.json_output import json_mode
from devservices.utils.json_output import json_requested

sentry_environment = (
    "development" if os.environ.get("IS_DEV", default="0") == "1" else "production"
)
if os.environ.get("CI", default="false") == "true":
    sentry_environment = "CI"

disable_sentry = os.environ.get("DEVSERVICES_DISABLE_SENTRY", default="0") == "1"
logging.basicConfig(level=logging.INFO)
current_version = metadata.version("devservices")
# devservices supports both sentry-sdk 2.x and 3.x
sentry_sdk_major_version = int(SENTRY_SDK_VERSION.split(".")[0])

error_trace_ids: set[str] = set()

# Commands that run docker. The others only read configs and state, or run
# supervisor programs, so they work while Docker is down.
DOCKER_COMMANDS = frozenset(
    {"up", "down", "status", "logs", "purge", "reset", "toggle"}
)


def before_send_error(event: Event, hint: Hint) -> Event | None:
    """Drop errors from the user's environment and track the trace IDs of the others.

    This function is used as a before_send callback for Sentry. Errors that the
    user's environment causes, such as a stopped Docker daemon, are not sent.
    It adds the trace_id to error_trace_ids set for non-info level events.
    """
    exc_info = hint.get("exc_info")
    exc = exc_info[1] if exc_info is not None else None
    if isinstance(exc, BaseException) and is_environment_error(exc):
        return None
    if event["level"] != "info":
        trace_id = event["contexts"]["trace"]["trace_id"]
        if isinstance(trace_id, str):
            error_trace_ids.add(trace_id)
    return event


def sentry_sdk_version_options(
    major_version: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the LoggingIntegration options and the extra init options for a sentry-sdk major version.

    sentry-sdk 3.x renamed LoggingIntegration's sentry_logs_level option to level
    and captures Sentry logs by default, which 2.x only does with capture_sentry_logs.
    3.x also changed defaults that 2.x had: it no longer turns error logs into
    events, attaches stack traces to messages, adds the user to spans and logs, and
    sends every stack frame variable. The 3.x options keep the 2.x behavior.
    """
    if major_version < 3:
        return {"sentry_logs_level": logging.DEBUG, "capture_sentry_logs": True}, {}
    denylist = {
        "mode": "denylist",
        "terms": ["forwarded", "-ip", "remote-", "via", "-user"],
    }
    return {"level": logging.DEBUG, "event_level": logging.ERROR}, {
        "attach_stacktrace": False,
        "data_collection": {
            "user_info": False,
            "http_bodies": [],
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "database_query_data": False,
            "queues": False,
            "http_headers": {"request": denylist},
            "cookies": denylist,
            "url_query_params": denylist,
            "stack_frame_variables": {"mode": "denylist"},
        },
    }


if not disable_sentry:
    logging_integration_options, version_init_options = sentry_sdk_version_options(
        sentry_sdk_major_version
    )

    init(
        dsn="https://56470da7302c16e83141f62f88e46449@o1.ingest.us.sentry.io/4507946704961536",
        traces_sample_rate=1.0,
        trace_lifecycle="stream",
        profile_session_sample_rate=1.0,
        profile_lifecycle="trace",
        integrations=[
            ArgvIntegration(),
            LoggingIntegration(**logging_integration_options),
        ],
        # By default the Sentry SDK loads integrations for all relevant libraries in
        # the venv. When running devservices in the seer directory we end up loading
        # Hugging Face, OpenAI, Anthropic and Celery. Likewise in sentry we end up
        # loading Django, Redis and boto3. This is in spite of devservices not
        # actually using those libraries. By disabling this behaviour we can reduce
        # startup time for devservices.
        auto_enabling_integrations=False,
        environment=sentry_environment,
        before_send=before_send_error,
        release=current_version,
        **version_init_options,
    )
    username = getpass.getuser()
    set_user({"username": username})
    set_tag("user_platform", platform.platform())
    if sentry_environment == "CI":
        set_context(
            "github",
            {
                "github_action": os.environ.get("GITHUB_ACTION"),
                "github_action_path": os.environ.get("GITHUB_ACTION_PATH"),
                "github_repository": os.environ.get("GITHUB_REPOSITORY"),
                "github_ref_name": os.environ.get("GITHUB_REF_NAME"),
                "github_run_id": os.environ.get("GITHUB_RUN_ID"),
                "github_url": f"{os.environ.get('GITHUB_SERVER_URL')}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{os.environ.get('GITHUB_RUN_ID')}",
                "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                "github_workflow": os.environ.get("GITHUB_WORKFLOW"),
                "github_workflow_run_id": os.environ.get("GITHUB_WORKFLOW_RUN_ID"),
                "github_sha": os.environ.get("GITHUB_SHA"),
            },
        )
    try:
        git_version = get_git_version()
        set_tag("git_version", git_version)
    except GitError as e:
        capture_exception(e, level="info")
        logging.debug("Failed to get git version: %s", e)
        set_tag("git_version", "unknown")


@atexit.register
def cleanup() -> None:
    flush()


def main() -> None:
    console = Console()
    set_tag("devservices_version", current_version)
    parser = argparse.ArgumentParser(
        prog="devservices",
        description="CLI tool for managing service dependencies.",
        usage="devservices [-h] [--version] COMMAND ...",
    )
    parser.add_argument("--version", action="version", version=current_version)
    parser.add_argument(
        "-c",
        "--config",
        help="Path to a custom devservices config file",
        default=None,
    )

    subparsers = parser.add_subparsers(dest="command", title="commands", metavar="")

    up.add_parser(subparsers)
    down.add_parser(subparsers)
    list_dependencies.add_parser(subparsers)
    list_services.add_parser(subparsers)
    status.add_parser(subparsers)
    logs.add_parser(subparsers)
    update.add_parser(subparsers)
    purge.add_parser(subparsers)
    serve.add_parser(subparsers)
    toggle.add_parser(subparsers)
    foreground.add_parser(subparsers)
    reset.add_parser(subparsers)

    args = parser.parse_args()

    output_json = json_requested(args)

    if args.command in DOCKER_COMMANDS:
        with json_mode(output_json):
            try:
                check_docker_compose_version()
            except DockerDaemonNotRunningError as e:
                capture_exception(e, level="info")
                console.failure(str(e))
                exit(1)
            except DockerComposeInstallationError as e:
                capture_exception(e, level="info")
                console.failure(
                    "Failed to ensure docker compose is installed and up-to-date"
                )
                exit(1)

    if "debug" in args and args.debug:
        logger = logging.getLogger(LOGGER_NAME)
        logger.setLevel(logging.DEBUG)

    if args.command:
        exc: BaseException | None = None
        with start_span(name=args.command, attributes={"sentry.op": "command"}) as span:
            try:
                args.func(args)
            except DependencyCycleError as e:
                capture_exception(e, level="info")
                with json_mode(output_json):
                    console.failure(
                        f"{e}. Remove one of these dependencies from its devservices config."
                    )
                exc = SystemExit(1)
            except BaseException as e:  # noqa: BLE001 re-raised after the span records its status
                exc = e

            if span.trace_id in error_trace_ids:
                span.status = "error"
            else:
                span.status = "ok"

        if isinstance(exc, KeyboardInterrupt):
            _die_by_sigint()
        if exc is not None:
            raise exc
    else:
        parser.print_help()


def _die_by_sigint() -> NoReturn:
    """Exit by SIGINT, so a parent shell or loop sees the interrupt instead of a failure."""
    sys.stderr.write("Interrupted\n")
    flush()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGINT)
    raise KeyboardInterrupt


if __name__ == "__main__":
    main()
