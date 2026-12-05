"""古籍插图描线校对台（Flask）。

模块划分：
- db.py       SQLite 连接与表结构
- render.py   按落笔顺序合成墨线/橡皮，输出透明 PNG（服务端清稿与导出共用）
- demo_art.py 内置演示底稿与一套演示笔迹
- server.py   Flask 路由与应用工厂
"""

__version__ = "1.0.0"
