#!/usr/bin/env python3
"""
自动容灾监控 — 运行在 Windows 上。
通过 SSH 隧道检测生产 MySQL，故障时自动提升本地副本并切换流量。
"""
import logging
import os
import socket
import subprocess
import time

import paramiko

logging.basicConfig(level=logging.INFO, format="%(asctime)s [FAILOVER] %(message)s")
logger = logging.getLogger("failover")

# ── Config ──
CHECK_INTERVAL = 10
FAILURE_THRESHOLD = 3  # 30s 连续失败触发
PROMOTED = False

# Production access (via jump box)
JUMP = os.environ.get("JUMP_HOST", "").strip()
PROD = os.environ.get("PROD_HOST", "").strip()
KEY = os.environ.get("SSH_KEY")
PROD_PASS = os.environ.get("PROD_PASS")
REPLICA_PASS = os.environ.get("FAILOVER_REPLICA_PASS")
REPLICA_URL = os.environ.get("FAILOVER_DATABASE_URL", "")
PROJECT_DIR = "/opt/vllm_ascend_dashboard"


def check_primary() -> bool:
    """Test production MySQL via SSH tunnel."""
    try:
        s = socket.socket()
        s.settimeout(5)
        s.connect(("127.0.0.1", 3307))
        s.close()
        return True
    except Exception:
        return False


def run_ssh(cmd: str, input_text: str) -> None:
    """Run command on production via jump box."""
    key = paramiko.RSAKey.from_private_key_file(KEY)
    jump = paramiko.SSHClient()
    jump.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    jump.connect(JUMP, username="root", pkey=key, timeout=30)
    jump.get_transport().set_keepalive(30)
    c = jump.get_transport().open_channel("direct-tcpip", (PROD, 22), ("", 0))
    prod = paramiko.SSHClient()
    prod.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    prod.connect(PROD, username="root", password=PROD_PASS, sock=c, timeout=30)
    try:
        stdin, stdout, _ = prod.exec_command(cmd, timeout=60)
        stdout.channel.set_combine_stderr(True)
        stdin.write(input_text)
        stdin.flush()
        stdin.channel.shutdown_write()
        stdout.read()
        if stdout.channel.recv_exit_status() != 0:
            raise RuntimeError("Remote replica switch failed")
    finally:
        prod.close()
        jump.close()


def promote_local():
    """Promote local MySQL replica to primary."""
    logger.info("PROMOTING LOCAL REPLICA")
    cmds = [
        "STOP REPLICA; RESET REPLICA ALL",
        "SET GLOBAL read_only=OFF; SET GLOBAL super_read_only=OFF",
    ]
    # Pass the secret through the environment, never as a CLI argument.
    mysql = [
        "docker", "exec", "-e", "MYSQL_PWD", "vllm-mysql-replica-node-a", "mysql", "-uroot",
    ]
    env = {**os.environ, "MYSQL_PWD": REPLICA_PASS}
    for cmd in cmds:
        subprocess.run([*mysql, "-e", cmd], env=env, capture_output=True, timeout=10, check=True)

    r = subprocess.run(
        [*mysql, "-N", "-e", "SELECT 1"], env=env, capture_output=True, text=True, timeout=10,
    )
    return r.stdout.strip() == "1"


def switch_apps_to_replica():
    """Update production apps to point to Windows MySQL via SSH tunnel."""
    # Keep the connection string out of the remote command and captured logs.
    logger.info("Switching apps to replica")
    update = f"s|^DATABASE_URL=.*|DATABASE_URL={REPLICA_URL}|\n"
    run_ssh(
        f"cd {PROJECT_DIR} && sed -i -f - .env.production && "
        "docker compose --env-file .env.production "
        "-f deploy/compose/production/compose.yml --profile full "
        "up -d --force-recreate --no-build backend scheduler collector 2>&1",
        update,
    )


def main():
    global PROMOTED
    if not all((JUMP, PROD, KEY, PROD_PASS, REPLICA_PASS, REPLICA_URL)):
        raise RuntimeError("Missing private SSH or replica configuration; failover monitor disabled")
    if not REPLICA_URL.startswith("mysql+aiomysql://") or any(
        c.isspace() or c in "|&\\$#'\"" for c in REPLICA_URL
    ):
        raise ValueError("Use a single-line FAILOVER_DATABASE_URL with URL-encoded credentials")
    failures = 0

    logger.info("Failover monitor started (primary=127.0.0.1:3307)")

    while True:
        ok = check_primary()
        if ok:
            if failures > 0:
                logger.info("Primary recovered after %d failures", failures)
            failures = 0
        else:
            failures += 1
            logger.warning("Primary DOWN (%d/%d)", failures, FAILURE_THRESHOLD)

        if failures >= FAILURE_THRESHOLD and not PROMOTED:
            logger.error("FAILOVER TRIGGERED")
            if promote_local():
                PROMOTED = True
                logger.info("Replica promoted — switching apps")
                switch_apps_to_replica()
                logger.info("FAILOVER COMPLETE")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
