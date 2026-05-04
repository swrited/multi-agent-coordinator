#!/usr/bin/env python3
"""初始化 Multi-Agent Coordinator 共享目录和 Ledger。"""
import sys, os, json
from pathlib import Path

# 追加 skill 路径
sys.path.insert(0, str(Path(__file__).parent))

from coordinator import Coordinator, resolve_paths, utc_now_iso

def main():
    shared_home = os.environ.get("COORD_SHARED_HOME", str(Path.home() / ".qclaw" / "shared"))
    group_id = os.environ.get("COORD_GROUP_ID", "default")
    
    paths = resolve_paths(shared_home=shared_home, group_id=group_id)
    coord = Coordinator(paths)
    
    result = coord.init()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    
    # 写一个便利的配置说明文件
    cfg_path = Path(shared_home) / "COORDINATOR_CONFIG.json"
    cfg = {
        "shared_home": shared_home,
        "group_id": group_id,
        "ledger_path": str(paths.ledger_path),
        "initialized_at": utc_now_iso(),
        "agent_id_env_var": "OPENCLAW_AGENT_ID",
        "python_path": sys.executable,
        "coordinator_script": str(Path(__file__).parent / "coordinator.py"),
    }
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print(f"\n配置文件已写入: {cfg_path}")

if __name__ == "__main__":
    main()
