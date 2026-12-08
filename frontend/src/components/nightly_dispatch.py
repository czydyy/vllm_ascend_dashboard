# -*- coding: utf-8 -*-
"""Trigger vllm-ascend nightly test workflows via GitHub API."""
import sys

import requests

GITHUB_API = "https://api.github.com"
REPO = "vllm-project/vllm-ascend"
WORKFLOWS = [
    "schedule_nightly_test_a2.yaml",
    "schedule_nightly_test_a3.yaml",
    "schedule_nightly_test_310p.yaml",
    "schedule_nightly_test_a3_560t.yaml",
    "schedule_nightly_test_a5.yaml",
]


def get_headers(token: str):
    if not token:
        raise ValueError("请配置 Actions 专用 GitHub Token")
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def trigger_workflow(workflow_filename, token):
    response = requests.post(
        f"{GITHUB_API}/repos/{REPO}/actions/workflows/{workflow_filename}/dispatches",
        headers=get_headers(token),
        json={
            "ref": "main",
            "inputs": {
                "vllm_ascend_branch": "main",
                "test_cases": "all",
                "skip_build_image": "true",
                "drain_pr_runs": True,
                "image_repo_suffix": "-presmoke",
            },
        },
        timeout=30,
    )
    response.raise_for_status()
    return response


def handler(event, context):
    token = context.getUserData("GITHUB_TOKEN")
    for workflow in WORKFLOWS:
        try:
            print(f"Dispatching {workflow}...")
            trigger_workflow(workflow, token)
            print(f"  {workflow}: dispatched successfully")
        except Exception as exc:
            print(f"  {workflow}: failed - {exc}", file=sys.stderr)
    print("Done.")
