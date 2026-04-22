#!/usr/bin/env python3
"""ROS2 node that ranks NoMaD candidate actions with NWM."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

import numpy as np
import rclpy
import torch
from PIL import Image
from rclpy.node import Node
from std_msgs.msg import Int32MultiArray, UInt8MultiArray


ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from plan_once import OnlinePlanner, load_config, load_model_bundle, transform  # noqa: E402


DEFAULT_REQUEST_TOPIC = "/nwm/ranking/request"
DEFAULT_RESULT_TOPIC = "/nwm/ranking/result"


def deserialize_ranking_request(payload: bytes) -> dict:
    with np.load(io.BytesIO(payload), allow_pickle=False) as data:
        return {
            "request_id": int(np.asarray(data["request_id"]).reshape(-1)[0]),
            "context_images": np.asarray(data["context_images"], dtype=np.uint8),
            "goal_image": np.asarray(data["goal_image"], dtype=np.uint8),
            "sampled_actions": np.asarray(data["sampled_actions"], dtype=np.float32),
        }


def _prepare_obs_image(context_images: np.ndarray, expected_context: int, device: torch.device) -> torch.Tensor:
    if context_images.ndim != 4 or context_images.shape[-1] != 3:
        raise ValueError(f"context_images must have shape [T, H, W, 3], got {context_images.shape}")

    if context_images.shape[0] >= expected_context:
        selected = context_images[-expected_context:]
    else:
        pad_count = expected_context - context_images.shape[0]
        pad = np.repeat(context_images[:1], pad_count, axis=0)
        selected = np.concatenate((pad, context_images), axis=0)

    obs = torch.stack([transform(Image.fromarray(img, mode="RGB")) for img in selected]).unsqueeze(0)
    return obs.to(device)


def _prepare_goal_image(goal_image: np.ndarray, device: torch.device) -> torch.Tensor:
    if goal_image.ndim != 3 or goal_image.shape[-1] != 3:
        raise ValueError(f"goal_image must have shape [H, W, 3], got {goal_image.shape}")

    goal = transform(Image.fromarray(goal_image, mode="RGB")).unsqueeze(0).unsqueeze(0)
    return goal.to(device)


class NwmRankerNode(Node):
    def __init__(self, cli_args):
        super().__init__("nwm_ranker")
        self.cli_args = cli_args
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.get_logger().info(f"Loading NWM planner on device={self.device}")

        config = load_config(cli_args.exp)
        model_bundle = load_model_bundle(
            config,
            cli_args.ckp,
            self.device,
            compile_model=not cli_args.no_compile,
        )
        self.planner = OnlinePlanner(cli_args, config, model_bundle, self.device)

        self.request_sub = self.create_subscription(
            UInt8MultiArray,
            cli_args.request_topic,
            self._request_cb,
            10,
        )
        self.result_pub = self.create_publisher(
            Int32MultiArray,
            cli_args.result_topic,
            10,
        )
        self.get_logger().info(
            f"Ready. request_topic='{cli_args.request_topic}', result_topic='{cli_args.result_topic}', "
            f"metric_waypoint_spacing={cli_args.metric_waypoint_spacing:.4f} m"
        )

    def _publish_result(self, request_id: int, best_index: int):
        msg = Int32MultiArray()
        msg.data = [int(request_id), int(best_index)]
        self.result_pub.publish(msg)

    def _request_cb(self, msg: UInt8MultiArray):
        try:
            request = deserialize_ranking_request(bytes(msg.data))
        except Exception as exc:  # pylint: disable=broad-except
            self.get_logger().error(f"Failed to decode ranking request: {exc}")
            return

        request_id = int(request["request_id"])
        try:
            obs_image = _prepare_obs_image(
                request["context_images"],
                self.planner.num_cond,
                self.device,
            )
            goal_image = _prepare_goal_image(request["goal_image"], self.device)
            sampled_actions = torch.as_tensor(request["sampled_actions"], dtype=torch.float32)

            result = self.planner.rank_candidates(
                obs_image=obs_image,
                goal_image=goal_image,
                candidate_actions=sampled_actions,
                dataset_name=None,
                candidate_representation="waypoints",
                candidate_units="metric",
                metric_waypoint_spacing=self.cli_args.metric_waypoint_spacing,
            )
            best_index = int(result["best_index"])
            self.get_logger().info(
                f"Ranked request {request_id}: best_index={best_index}, "
                f"best_score={float(result['scores'][best_index]):.4f}"
            )
        except Exception as exc:  # pylint: disable=broad-except
            self.get_logger().error(
                f"Ranking failed for request {request_id}: {exc}. Falling back to sample 0."
            )
            best_index = 0

        self._publish_result(request_id, best_index)


def build_arg_parser():
    parser = argparse.ArgumentParser(description="Rank NoMaD sampled actions with NWM over ROS2.")
    parser.add_argument("--exp", type=str, required=True, help="NWM experiment config file.")
    parser.add_argument(
        "--metric_waypoint_spacing",
        type=float,
        default=0.25,
        help="Meters per NWM waypoint unit for incoming candidate actions in metric units.",
    )
    parser.add_argument("--ckp", type=str, default="0100000", help="Checkpoint name.")
    parser.add_argument("--num_repeat_eval", type=int, default=3, help="How many times to score each candidate.")
    parser.add_argument("--rollout_stride", type=int, default=1, help="Temporal stride for rollout.")
    parser.add_argument("--request_topic", type=str, default=DEFAULT_REQUEST_TOPIC, help="Incoming ranking request topic.")
    parser.add_argument("--result_topic", type=str, default=DEFAULT_RESULT_TOPIC, help="Outgoing ranking result topic.")
    parser.add_argument("--no_compile", action="store_true", help="Skip torch.compile for faster startup / debugging.")
    return parser


def main(args=None):
    rclpy.init(args=args)
    stripped = rclpy.utilities.remove_ros_args(sys.argv)
    cli_args = build_arg_parser().parse_args(stripped[1:])

    node = NwmRankerNode(cli_args)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
