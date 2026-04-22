# NoMaD + NWM Two-Machine Ranking Proof of Concept

This repo now supports a proof-of-concept pipeline where:

- the Jetson runs NoMaD navigation
- a separate desktop with stronger GPUs runs NWM ranking
- NoMaD samples action trajectories, sends them with the current image context and selected subgoal image to NWM over ROS2
- NWM returns the index of the best sampled trajectory
- NoMaD uses that index instead of always taking sample `0`

If the ranker is disabled, NoMaD keeps the old behavior.

## What Changed

- `src/nomad_nav/nomad_nav/navigate.py`
  NoMaD now publishes an NWM ranking request and waits for a reply before choosing the sampled action.
- `src/nomad_nav/nomad_nav/nwm_request.py`
  Packs context images, goal image, and sampled actions into a ROS-friendly byte payload.
- `src/nwm_source_code/nwm_ranker_node.py`
  ROS2 node that receives ranking requests, runs NWM candidate ranking, and sends back the best sample index.

## Topics Used

- request topic: `/nwm/ranking/request`
- reply topic: `/nwm/ranking/result`

The request payload includes:

- current NoMaD context images
- the currently selected topomap subgoal image
- sampled NoMaD action trajectories

The response payload includes:

- request id
- best sampled action index

## Timeout Behavior

`navigate.py` now treats `nwm_ranking_timeout_sec <= 0` as "wait forever".

That means for proof of concept you can leave it at the default infinite wait and the robot will block until the desktop ranker responds.

## Machine Split

Yes, you can move `nwm_source_code` to the desktop by itself in a different ROS2 workspace and still use this setup, as long as:

- both machines can see each other over the network
- both machines use the same `ROS_DOMAIN_ID`
- both machines use compatible ROS2 middleware settings
- the desktop has `rclpy`, `std_msgs`, and the Python dependencies needed by `nwm_source_code`
- the Jetson and desktop agree on the request and response topic names

This is easier than a custom message setup because the bridge uses only standard ROS message types:

- `std_msgs/UInt8MultiArray`
- `std_msgs/Int32MultiArray`

So you do not need to copy a custom interface package to both machines.

## Suggested Layout

Jetson workspace:

```text
jetson_ws/
  src/
    nomad_nav/
    scout_base/
    ...
```

Desktop workspace:

```text
desktop_ws/
  src/
    nwm_source_code/
```

The desktop side does not need the full NoMaD stack for this bridge.

## Jetson Side

Build and source your ROS2 workspace as usual, then run navigation with ranking enabled:

```bash
ros2 launch nomad_nav nomad_navigate.launch.py \
  topomap_dir:=YOUR_TOPOMAP \
  enable_nwm_ranking:=true \
  nwm_ranking_timeout_sec:=-1.0
```

Notes:

- `nwm_ranking_timeout_sec:=-1.0` means wait forever
- if you later want fallback behavior again, set it to a positive number of seconds

## Desktop Side

On the desktop, source ROS2 so `rclpy` can create a node, then run the ranker:

```bash
python src/nwm_source_code/nwm_ranker_node.py \
  --exp config/nwm_cdit_s.yaml \
  --metric_waypoint_spacing 0.25 \
  --ckp 0100000
```

Run that command from inside `src/nwm_source_code`, or adjust the paths if you run it from somewhere else.

Example from inside the desktop workspace root:

```bash
cd ~/desktop_ws/src/nwm_source_code
python nwm_ranker_node.py --exp config/nwm_cdit_s.yaml --metric_waypoint_spacing 0.25 --ckp 0100000
```

You may also want:

```bash
python nwm_ranker_node.py \
  --exp config/nwm_cdit_s.yaml \
  --metric_waypoint_spacing 0.25 \
  --ckp 0100000 \
  --no_compile
```

Use `--no_compile` if startup time or debugging is more important than maximum runtime performance.
Use `--metric_waypoint_spacing` to tune how incoming NoMaD metric actions are converted into NWM waypoint units. The current starting value is `0.25`.

## Networking Checklist

Before testing, make sure both machines have matching ROS2 networking settings. Common setup:

```bash
export ROS_DOMAIN_ID=10
```

If you are explicitly setting middleware, make it match on both machines too.

Useful quick checks:

- on the desktop, run the ranker and confirm it starts without Python import errors
- on the Jetson, start navigation and watch for "Waiting indefinitely for NWM ranking result."
- on either machine, use `ros2 topic list` and confirm `/nwm/ranking/request` and `/nwm/ranking/result` appear

## Important Assumption

NWM is currently ranking against the selected NoMaD subgoal image from the topomap, not the final mission goal image.

That matches the current NoMaD control flow best, because the sampled actions are conditioned on the currently selected subgoal.

## Current Limitations

- the Jetson navigation loop blocks while waiting for NWM
- the ranker is intended for proof of concept, not low-latency closed-loop control
- the desktop node is currently a Python script, not a packaged ROS2 executable

## Quick Summary

For your intended setup, the answer is yes:

- Jetson runs `nomad_nav`
- desktop runs `nwm_source_code/nwm_ranker_node.py`
- both machines share ROS2 over the network
- NoMaD sends context plus sampled actions
- NWM sends back the best sample index

That should work fine for a proof of concept if the ROS2 networking and Python environments are set up correctly on both ends.
