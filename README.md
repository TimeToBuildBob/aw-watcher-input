aw-watcher-input
================

Track your keypresses and mouse movements with [ActivityWatch](https://activitywatch.net).

NOTE: Work in progress, contributions welcome!

NOTE: This does not track *which* keys you press, only that you pressed any key some number of times in a given time span. This is **not a keylogger**, and never will be (due to the massive security and privacy implications).


# Build

Make sure you have Python 3.7+ and `poetry` installed, then install with `poetry install`.


# Usage

Run `poetry run aw-watcher-input --help` for usage instructions.

The watcher sends one event every `poll_time` seconds (default 5). Plain numbers are seconds; you can also write e.g. `30s`, `2m` or `1h`. Change it with `--poll-time`, or set `poll_time` in `aw-watcher-input.toml` in the ActivityWatch config directory (e.g. `~/.config/activitywatch/aw-watcher-input/` on Linux), which is useful when aw-qt starts the watcher without arguments. A commented-out default config is written there on first run.

We might eventually create binary builds (like the ones bundled with ActivityWatch for aw-watcher-afk and aw-watcher-window) to make it easier to get this watcher up and running, but it's still a bit too early for that.


## Wayland

On Wayland, programs cannot see global keyboard and mouse input, so the usual listeners count nothing. When `WAYLAND_DISPLAY` is set, aw-watcher-input instead reads the input devices in `/dev/input/event*` directly (with evdev), which needs read access to them:

```sh
sudo usermod -aG input $USER   # then log out and in again
```

Be aware of what this allows: every program you run can then read all your keyboard and mouse input, including which keys you press. aw-watcher-input itself only counts presses, clicks and movement.

If no keyboard or pointer device is readable, aw-watcher-input logs a warning and falls back to the usual listeners, which only see XWayland windows.

To undo it, remove yourself from the group and log in again:

```sh
sudo gpasswd -d $USER input
```

## Custom visualization

This watcher ships with an **experimental** custom visualization which needs special configuration. 

**NOTE:** This is a work-in-progress. Custom visualizations is an experimental feature with little to no decent documentation, so far.

First, you need to build it, which you can do by:

```sh
cd visualization/
npm install
npm run build
```

You can then configure aw-server or aw-server-rust to host the custom visualization.

To do so for aw-server, add the following to your config file (with the correct path!):

```toml
[server.custom_static]
aw-watcher-input = "/home/user/path/to/aw-watcher-input/visualization/dist"
```

For aw-server-rust, instead add the following to your config file (with the correct path!):

```toml
[custom_static]
aw-watcher-input = "/home/user/path/to/aw-watcher-input/visualization/dist"
```

You then need to restart aw-server/aw-server-rust for the changes to take effect.

Once the server is restarted, you can open the Activity view in the web UI, click "Edit view", then "Add visualization", then click the cogwheel and select "Custom visualization". This will open a popup asking for which visualization, here enter "aw-watcher-input".

It should now work. Click save and you're done!

The custom visualization supports both light and dark mode, and will follow the ActivityWatch Theme setting (including "Auto (System)").

# Notes

This was massively inspired by ulogme by @karpathy, here's a screenshot of how it looks:

![screenshot of ulogme](https://karpathy.github.io/assets/ulogme_sv2.jpeg)

The idea is that we can do the same thing with ActivityWatch, and this watcher is an attempt to incorporate this specific part.

Here's a link to the blog post where he presents it: https://karpathy.github.io/2014/08/03/quantifying-productivity/
