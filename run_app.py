"""PyInstaller 入口（包内相对导入需要以模块方式加载）。"""

from framevoice.__main__ import run


if __name__ == "__main__":
    run()
