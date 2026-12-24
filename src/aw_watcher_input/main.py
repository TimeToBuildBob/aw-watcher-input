import logging
import math
from datetime import datetime, timezone
from time import sleep
from typing import Dict, Optional, Tuple

import aw_client
import click
from aw_core import Event
from aw_watcher_afk.listeners import KeyboardListener, MouseListener

from aw_watcher_input.config import load_config, parse_duration

logger = logging.getLogger(__name__)


def build_event(
    last_run: datetime,
    now: datetime,
    keyboard_data: Dict[str, int],
    mouse_data: Dict[str, int],
    seq: int,
    poll_time: float,
) -> Tuple[Event, float]:
    """Build the event for one poll window, and the pulsetime to send it with.

    Idle windows (all-zero counts) carry identical data and are sent as
    heartbeats that merge into one long event.

    Input windows are independent measurements: two consecutive windows can
    have the same counts, and heartbeat merging would fold them into a single
    event that keeps only one window's counts (#48). Merging only happens for
    events with identical data, so every input window is tagged with its own
    sequence number, which makes its data unique.
    """
    data = dict(**keyboard_data, **mouse_data)
    if all(count == 0 for count in data.values()):
        pulsetime = poll_time + 0.1
    else:
        data["seq"] = seq
        pulsetime = 0.0
    return Event(timestamp=last_run, duration=(now - last_run), data=data), pulsetime


class Duration(click.ParamType):
    name = "duration"

    def convert(self, value, param, ctx):
        try:
            return parse_duration(value)
        except ValueError as e:
            self.fail(str(e), param, ctx)


@click.command()
@click.option("--host", default=None, help="Hostname of the aw-server to connect to.")
@click.option(
    "--port", default=None, type=int, help="Port of the aw-server to connect to."
)
@click.option("--testing", is_flag=True)
@click.option("--verbose", is_flag=True, help="Log every event.")
@click.option(
    "--poll-time",
    default=None,
    type=Duration(),
    help="Time between events, e.g. 5, 30s, 2m or 1h. Defaults to poll_time in the config file (5).",
)
def main(
    testing: bool,
    host: Optional[str],
    port: Optional[int],
    verbose: bool,
    poll_time: Optional[float],
):
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO)
    if poll_time is None:
        try:
            poll_time = parse_duration(load_config(testing)["poll_time"])
        except ValueError as err:
            raise click.BadParameter(f"poll_time in the config file: {err}")
    if not math.isfinite(poll_time) or poll_time <= 0:
        raise click.BadParameter("poll_time must be a finite number greater than 0")
    logger.info("Starting watcher...")
    client = aw_client.ActivityWatchClient(
        "aw-watcher-input", testing=testing, host=host, port=port
    )

    # Register before connecting: the queue creates the bucket and retries
    # delivery even if the server is still starting (e.g. during a slow boot).
    bucket_name = "{}_{}".format(client.client_name, client.client_hostname)
    eventtype = "os.hid.input"
    client.create_bucket(bucket_name, eventtype, queued=True)
    client.connect()

    keyboard = KeyboardListener()
    keyboard.start()
    mouse = MouseListener()
    mouse.start()

    now = datetime.now(tz=timezone.utc)
    seq = 0

    while True:
        last_run = now

        # we want to ensure that the polling happens with a predictable cadence
        time_to_sleep = poll_time - datetime.now().timestamp() % poll_time
        # ensure that the sleep time is between 0 and poll_time (if system time is changed, this might be negative)
        time_to_sleep = max(min(time_to_sleep, poll_time), 0)
        sleep(time_to_sleep)

        now = datetime.now(tz=timezone.utc)

        # If input:    Send a heartbeat with data, ensure the span is correctly set, and don't use pulsetime.
        # If no input: Send a heartbeat with all-zeroes in the data, use a pulsetime.
        # FIXME: Doesn't account for scrolling
        # FIXME: Counts both keyup and keydown
        keyboard_data = keyboard.next_event()
        mouse_data = mouse.next_event()
        seq += 1
        e, pulsetime = build_event(
            last_run, now, keyboard_data, mouse_data, seq, poll_time
        )

        if pulsetime > 0:
            logger.debug("No new input")
        else:
            logger.debug(f"New input: {e}")

        client.heartbeat(bucket_name, e, pulsetime=pulsetime, queued=True)
