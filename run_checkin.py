#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时签到入口（跨平台）：cron / Windows 任务计划程序直接调它即可。
设备信息已包含在 trae_sms_accounts.json 里；日志写到 logs/checkin-YYYY-MM-DD.log。
"""
import datetime
import os
import subprocess
import sys
import time


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    os.chdir(base)

    acc_path = os.path.join(base, "trae_sms_accounts.json")
    if not os.path.isfile(acc_path):
        print("未找到 trae_sms_accounts.json，请先运行 setup.py 登录", file=sys.stderr)
        return 1
    with open(acc_path, "r", encoding="utf-8") as fh:
        accounts = fh.read().strip()

    env = os.environ.copy()
    env["TRAE_ACCOUNTS"] = accounts

    log_dir = os.path.join(base, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "checkin-%s.log" % datetime.date.today().isoformat())

    with open(log_path, "a", encoding="utf-8") as log:
        log.write("===== %s =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        log.flush()
        proc = subprocess.run(
            [sys.executable, "-u", os.path.join(base, "trae_checkin.py")],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
