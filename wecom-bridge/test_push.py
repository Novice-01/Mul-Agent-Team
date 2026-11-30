"""只验证一件事：群机器人能不能推消息。填好 config.json 后直接运行。"""

import json
import os

import wxwork

BASE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
    CFG = json.load(f)

res = wxwork.send_to_group(CFG["webhook_url"], "桥接自检：能收到这条就说明推送通了。")
print(json.dumps(res, ensure_ascii=False, indent=2))
