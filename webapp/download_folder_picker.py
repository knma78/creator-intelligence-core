"""Invoked only by an explicit click in the local download UI."""
import json


def main():
    from tkinter import Tk, filedialog
    window = Tk()
    window.withdraw()
    try:
        window.attributes("-topmost", True)
        selected = filedialog.askdirectory(parent=window, title="选择 B站视频保存文件夹", mustexist=True)
        print(json.dumps(selected or "", ensure_ascii=True))
    finally:
        window.destroy()


if __name__ == "__main__":
    main()
