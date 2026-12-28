# =====================================================================
#  網頁遊戲按鍵巨集  game_macro.py
#
#  用法(在腳本資料夾內,由批次檔執行):
#      python ..\..\game_macro.py 腳本檔名.txt
#
#  資料夾結構:
#      上一層\
#      ├─ game_profile\          ← 共用的 Edge 登入資料(所有腳本共用)
#      └─ My_QuickMacro\
#         ├─ game_macro.py       ← 這支主程式(唯一一份)
#         └─ scripts\
#            ├─ scripts_01\      ← 每個腳本各有自己的資料夾,
#            ├─ scripts_02\        裡面放:腳本 .txt、.log 記錄檔、批次檔 .bat
#            └─ ...
#
#  功能:
#    1. 連到(或啟動)一個共用的 Edge 瀏覽器,並開一個專屬視窗載入遊戲
#    2. 讀取腳本 .txt,依照裡面的指令自動按鍵、點滑鼠
#    3. 用快捷鍵(例如 F8)開始 / 停止,視窗上方會顯示目前狀態
#    4. 啟動時,把腳本裡 INFO 指令寫的說明文字印在終端機
#    5. 同一份主程式可同時執行多個腳本(各自用自己的批次檔啟動)
#    6. 【重新讀取】按 F8 停止時只中斷腳本;
#       下一次按 F8 開始時,才重新讀取腳本檔,並清空終端機重新顯示說明
#    7. 【可關閉重新讀取】腳本裡寫 SET RELOAD 0 就不會重新讀取
#       (適合滑鼠連點這類不需要重讀的腳本);SET RELOAD 1 或不寫則會重讀
# =====================================================================

# ---------- 匯入需要的工具(Python 內建或已安裝的套件) ----------
import ctypes          # 呼叫 Windows 系統功能(防止睡眠、啟動鎖)
import json            # 處理 JSON 格式(把設定傳給網頁用)
import os              # 作業系統功能(用來清空終端機畫面)
import re              # 正規表示式(用來替換腳本裡的 $變數)
import subprocess      # 啟動其他程式(用來啟動 Edge)
import sys             # 系統資訊(命令列參數、是否打包成 exe)
import time            # 時間相關(等待、計算秒數)
from datetime import datetime    # 取得現在的日期時間
from pathlib import Path         # 處理檔案路徑
from playwright.sync_api import sync_playwright   # 控制瀏覽器的主角

# ===== 固定設定(要改網址、路徑,改這裡就好) =====
GAME_URL = "https://retrogamedeck.com/lifestorm2/play/"   # 遊戲網址
CDP_PORT = 9222                                  # Edge 開放給程式控制的連接埠
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"         # 連線位址(127.0.0.1 代表本機)
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"  # Edge 程式位置

# BASE_DIR:主程式所在的資料夾(My_QuickMacro)。
# 如果已被打包成 exe,就用 exe 所在的資料夾;否則用 .py 檔所在的資料夾。
BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
# PROFILE_DIR:Edge 的資料夾(登入資料都存在這)。
# 位於 My_QuickMacro 的上一層,所有腳本共用。
PROFILE_DIR = BASE_DIR.parent / "game_profile"

# ===== 全域狀態(這個腳本程序自己的記事本,不同腳本之間互不影響) =====
# on          : 巨集現在是否正在執行
# main        : 按 F8 當下記錄的滑鼠位置 (x, y)
# points      : 用 POINT 命名記錄的位置,例如 {"logout": (100, 200)}
# msg         : 提示框目前要顯示的文字
# need_reload : 下次按 F8 開始時,是否要先重新讀取腳本(停止過一次之後才需要)
state = {"on": False, "main": None, "points": {}, "msg": "", "need_reload": False}
config = {}       # 腳本讀進來的設定(快捷鍵、提示文字等),啟動時才填入
# SCRIPT:目前使用的腳本。path 是腳本檔位置,steps 是讀進來的動作清單。
# 重新讀取成功時,steps 會被換成新的內容。
SCRIPT = {"path": None, "steps": None}
LOG_FILE = None   # 記錄檔,啟動時才開啟

# 記錄「上一次推送給提示框的內容與時間」,用來判斷要不要重新推送
_pushed = {"snap": None, "t": 0.0}


class ScriptExit(Exception):
    """自訂的例外:腳本執行到 EXIT 指令時,用它通知主程式結束"""


# =====================================================================
#  小工具函式
# =====================================================================
def parse_duration(text):
    """把時間文字轉成毫秒。例如 '500ms'→500、'3s'→3000、'3m'→180000、'1h'→3600000"""
    t = text.lower()
    if t.endswith("ms"):
        return int(t[:-2])                 # 去掉最後 2 個字 "ms"
    if t.endswith("h"):
        return int(float(t[:-1]) * 3600000)
    if t.endswith("m"):
        return int(float(t[:-1]) * 60000)
    if t.endswith("s"):
        return int(float(t[:-1]) * 1000)
    return int(t)                          # 沒有單位就當作毫秒


def stamp():
    """回傳現在時間,格式:14時05分12秒(用在 cmd 的記錄)"""
    t = datetime.now()
    return f"{t.hour:02d}時{t.minute:02d}分{t.second:02d}秒"


def stamp_full():
    """回傳完整的日期時間,格式:2026-12-25 14:05:12(用在 log 檔的分隔線)"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_print(text):
    """同時輸出到終端機(cmd 視窗)與 log 檔"""
    print(text, flush=True)                # flush=True:立刻顯示,不要等
    if LOG_FILE:
        LOG_FILE.write(text + "\n")
        LOG_FILE.flush()                   # 立刻寫進檔案,避免當機時遺失


def clear_screen():
    """清空終端機畫面(Windows 用 cls,其他系統用 clear)。
       只清畫面,不會動到 log 檔。"""
    os.system("cls" if os.name == "nt" else "clear")


def print_banner(script_path, title):
    """印出腳本的啟動訊息,以及腳本裡用 INFO 指令寫的自訂說明文字。
       title 是 '啟動' 或 '重新讀取'。"""
    log_print(f"===== {stamp_full()} {title},使用腳本:{script_path.name}(開關快捷鍵 {config['hotkey']})=====")
    for line in config["info"]:
        log_print(line)


def fill(template, x, y):
    """把文字裡的 {x}、{y} 換成實際的滑鼠座標"""
    return template.replace("{x}", str(x)).replace("{y}", str(y))


# =====================================================================
#  啟動鎖:避免兩個腳本同時啟動 Edge 而互相干擾
#  原理:Windows 的「具名互斥鎖」。同一時間只有一個程序能拿到鎖,
#        其他程序會在這裡排隊等候,前一個放開後才輪到下一個。
#        程序就算當機,Windows 也會自動釋放,不會卡死。
# =====================================================================
def acquire_start_lock():
    """取得啟動鎖(最多等 60 秒),回傳鎖的代號;非 Windows 系統直接略過"""
    if sys.platform != "win32":
        return None
    k32 = ctypes.windll.kernel32
    # 告訴 ctypes 這些函式的參數與回傳型態,避免 64 位元系統出錯
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    handle = k32.CreateMutexW(None, False, "game_macro_edge_start")   # 鎖的名稱
    k32.WaitForSingleObject(handle, 60000)         # 排隊等候,上限 60000 毫秒
    return handle


def release_start_lock(handle):
    """放開啟動鎖,讓下一個腳本可以繼續"""
    if not handle:
        return
    k32 = ctypes.windll.kernel32
    k32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.ReleaseMutex(handle)
    k32.CloseHandle(handle)


# =====================================================================
#  讀取腳本檔(.txt)
# =====================================================================
def parse_target(args, names):
    """解析「位置」的寫法,有三種:
         @名稱   → 使用 POINT 記錄的位置
         x y     → 直接指定座標
         (沒寫)  → 使用 F8 記錄的位置
       回傳 (x, y, 名稱)"""
    if args and args[0].startswith("@"):
        ref = args[0][1:]                  # 去掉開頭的 @
        if ref not in names:
            raise ValueError(f"未定義的位置 @{ref}(請先用 POINT 宣告)")
        return None, None, ref
    if len(args) >= 2:
        return int(args[0]), int(args[1]), None
    return None, None, None


def load_script(path):
    """讀取腳本檔,回傳 (設定, 動作清單)。
       格式有錯時,會丟出 ValueError 並指出是第幾行。"""
    cfg = {"hotkey": "F8",                              # 開關快捷鍵(預設 F8)
           "reload": True,      # 按 F8 開始時是否重新讀取腳本(SET RELOAD 0 可關閉)
           "hint": "", "start": "", "stop": "", "no_pos": "",   # 各種提示文字
           "info": [],          # 啟動時印在終端機的說明文字(每行一筆)
           "points": [],        # 每筆是 (按鍵, 名稱, 訊息)
           "require": {}}       # 開始前必須先記錄的位置:名稱 -> 訊息
    variables = {}              # 腳本中用 SET 定義的變數
    names = set()               # 已宣告過的位置名稱
    root = []                   # 最外層的動作清單
    stack = [root]              # 目前所在的清單;遇到 LOOP 會往裡面一層

    def substitute(line):
        """把一行文字裡的 $變數 換成實際的值"""
        def repl(m):
            name = m.group(1)
            if name not in variables:
                raise ValueError(f"未定義的變數 ${name}")
            return variables[name]
        return re.sub(r"\$(\w+)", repl, line)

    text = path.read_text(encoding="utf-8-sig")        # utf-8-sig:相容記事本存的檔
    # 一行一行處理,no 是行號(從 1 開始)
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()                              # 去掉前後空白
        if not line or line.startswith("#"):            # 空行與 # 註解直接略過
            continue
        try:
            line = substitute(line)                     # 先替換 $變數
            head = line.split(None, 1)                  # 切成「指令」和「其餘內容」
            cmd = head[0].upper()                       # 指令轉大寫,所以大小寫都可以
            rest = head[1].strip() if len(head) > 1 else ""
            args = rest.split()                         # 把其餘內容再依空白切開
            cur = stack[-1]                             # 目前要把動作加到哪個清單

            if cmd == "SET":                            # SET 名稱 值
                name, _, value = rest.partition(" ")
                if not name or not value.strip():
                    raise ValueError("格式應為 SET 名稱 值")
                variables[name] = value.strip()
                if name == "RELOAD":                    # 特殊變數:是否重新讀取腳本
                    if value.strip() not in ("0", "1"):
                        raise ValueError("RELOAD 只能設為 0 或 1")
                    cfg["reload"] = (value.strip() == "1")
            elif cmd == "HOTKEY":                       # HOTKEY F8
                cfg["hotkey"] = args[0]
            elif cmd == "POINT":                        # POINT 按鍵 名稱 訊息
                parts = rest.split(None, 2)
                if len(parts) < 2:
                    raise ValueError("格式應為 POINT 按鍵 名稱 [訊息]")
                key, name = parts[0], parts[1]
                msg = parts[2] if len(parts) > 2 else ""
                cfg["points"].append((key, name, msg))
                names.add(name)
            elif cmd == "REQUIRE":                      # REQUIRE 名稱 訊息
                parts = rest.split(None, 1)
                if not parts:
                    raise ValueError("格式應為 REQUIRE 名稱 [訊息]")
                if parts[0] not in names:
                    raise ValueError(f"未定義的位置 {parts[0]}(請先用 POINT 宣告)")
                cfg["require"][parts[0]] = parts[1] if len(parts) > 1 else ""
            elif cmd == "INFO":                         # INFO 文字(啟動時印在終端機)
                cfg["info"].append(rest)
            elif cmd == "MSG_HINT":                     # 常駐的操作提示
                cfg["hint"] = rest
            elif cmd == "MSG_START":                    # 開始時顯示
                cfg["start"] = rest
            elif cmd == "MSG_STOP":                     # 停止時顯示
                cfg["stop"] = rest
            elif cmd == "MSG_NO_POS":                   # 還沒移動滑鼠就按快捷鍵時顯示
                cfg["no_pos"] = rest
            elif cmd == "LOOP":                         # LOOP 次數 … END
                count = int(args[0])
                if count < 1:
                    raise ValueError("次數必須 >= 1")
                body = []                               # 迴圈裡面的動作放這
                cur.append(("loop", count, body))
                stack.append(body)                      # 之後的動作改加到迴圈裡
            elif cmd == "END":                          # 結束最近的一個 LOOP
                if len(stack) == 1:
                    raise ValueError("END 沒有對應的 LOOP")
                stack.pop()
            elif cmd == "CLICK":                        # CLICK 按鈕 [位置]
                button = args[0].lower() if args else "left"
                if button not in ("left", "right", "middle"):
                    raise ValueError("按鍵必須是 left / right / middle")
                x, y, ref = parse_target(args[1:], names)
                cur.append(("click", button, x, y, ref))
            elif cmd == "MOVE":                         # MOVE [位置]
                x, y, ref = parse_target(args, names)
                cur.append(("move", x, y, ref))
            elif cmd == "KEY":                          # KEY 按鍵名稱
                cur.append(("key", args[0]))
            elif cmd == "WAIT":                         # WAIT 時間
                cur.append(("wait", parse_duration(args[0])))
            elif cmd == "LOG":                          # LOG 文字(印到 cmd 與 log 檔)
                cur.append(("log", rest))
            elif cmd == "EXIT":                         # 結束程式
                cur.append(("exit",))
            else:
                raise ValueError(f"未知指令 {cmd}")
        except (IndexError, ValueError) as e:
            # 把錯誤包裝成「第幾行有誤」,方便你找問題
            raise ValueError(f"第 {no} 行有誤:{raw}({e})")

    if len(stack) != 1:
        raise ValueError("LOOP 缺少對應的 END")
    if not root:
        raise ValueError("腳本沒有任何動作")
    return cfg, root


def reload_script():
    """重新讀取腳本檔(按 F8 開始時,如果之前停止過而且 RELOAD 為 1 就會呼叫)。
       成功:換上新設定與新動作、清空終端機、重新印出腳本說明,回傳 True。
       失敗:印出錯誤原因,保留舊版腳本不動,回傳 False(呼叫端不會啟動巨集)。"""
    global config
    path = SCRIPT["path"]
    try:
        new_cfg, new_steps = load_script(path)
    except FileNotFoundError:
        log_print(f"{stamp()} 重新讀取失敗:找不到腳本檔 {path.name}。不啟動,請修正後再按一次 {config['hotkey']}")
        return False
    except ValueError as e:
        log_print(f"{stamp()} 重新讀取失敗,不啟動,請修正後再按一次 {config['hotkey']}:{e}")
        return False

    config = new_cfg                       # 換上新設定(banner 才會印出新的內容)
    SCRIPT["steps"] = new_steps            # 換上新的動作清單
    clear_screen()                         # 清空終端機畫面(log 檔不受影響)
    print_banner(path, "重新讀取")
    return True


# =====================================================================
#  提示框:由 Python 主動把狀態「推送」到網頁
#  推送的內容包含:開關狀態、狀態文字,以及快捷鍵、提示文字、POINT 按鍵。
#  所以腳本重新讀取後,網頁不用重新整理,就會自動套用新設定。
# =====================================================================
def build_payload():
    """組出要推送給網頁的資料"""
    return {
        "on": state["on"],
        "msg": state["msg"],
        "hotkey": config["hotkey"],
        "hint": config["hint"],
        "points": [{"key": k, "name": n} for k, n, _ in config["points"]],
    }


def push_status(page, force=False):
    """把目前狀態寫進網頁上方的提示框。
       只有「內容改變」或「超過 1 秒沒推送」時才會真的寫入,避免太頻繁。"""
    payload = build_payload()
    snap = json.dumps(payload, sort_keys=True, ensure_ascii=False)   # 轉成文字方便比較
    now = time.time()
    # 內容沒變、而且距離上次推送不到 1 秒 → 不用重複推送
    if not force and snap == _pushed["snap"] and now - _pushed["t"] < 1.0:
        return
    try:
        # page.evaluate:在網頁裡執行一段 JavaScript。
        # 這裡呼叫網頁裡的 __macroRender 函式,並把資料傳進去。
        page.evaluate("r => window.__macroRender && window.__macroRender(r)", payload)
        _pushed["snap"] = snap
        _pushed["t"] = now
    except Exception:
        pass        # 網頁正在重新載入時會失敗,忽略即可,下一輪會再推送


# =====================================================================
#  執行腳本裡的動作
# =====================================================================
def sleep(page, ms):
    """等待指定的毫秒數。切成每 100ms 一小段,這樣按 F8 時能立刻停止,
       不用等整段時間(例如等 3 分鐘)結束。"""
    while ms > 0 and state["on"]:
        t = min(100, ms)
        page.wait_for_timeout(t)
        push_status(page)                  # 等待期間也持續更新提示框
        ms -= t


def resolve(x, y, ref):
    """決定動作要用哪個位置:有名稱用名稱 > 有座標用座標 > 否則用 F8 記錄的位置"""
    if ref:
        return state["points"][ref]
    if x is not None:
        return x, y
    return state["main"]


def run_steps(page, steps):
    """依序執行動作清單。遇到 LOOP 就遞迴(自己呼叫自己)執行裡面的動作。"""
    for step in steps:
        push_status(page)
        if not state["on"]:                # 被按了停止就立刻中斷
            return
        kind = step[0]                     # 動作種類
        if kind == "loop":
            _, count, body = step
            for _ in range(count):         # 重複 count 次
                if not state["on"]:
                    return
                run_steps(page, body)
        elif kind == "click":
            _, button, x, y, ref = step
            pos = resolve(x, y, ref)
            if pos:
                page.mouse.click(pos[0], pos[1], button=button)   # 點擊滑鼠
        elif kind == "move":
            _, x, y, ref = step
            pos = resolve(x, y, ref)
            if pos:
                page.mouse.move(pos[0], pos[1])                   # 移動滑鼠
        elif kind == "key":
            page.keyboard.press(step[1])                          # 按一下鍵盤
        elif kind == "wait":
            sleep(page, step[1])
        elif kind == "log":
            log_print(f"{stamp()} {step[1]}")
        elif kind == "exit":
            raise ScriptExit               # 丟出例外,讓主程式知道要結束了


# =====================================================================
#  快捷鍵事件:網頁偵測到按鍵後,會呼叫這兩個函式
#  注意:它們只更新 Python 端的狀態,畫面由 push_status 負責更新
# =====================================================================
def macro_toggle(x, y):
    """按下開關鍵(F8)時呼叫。x, y 是當下的滑鼠位置。"""
    if not state["on"]:
        # ----- 目前是關閉 → 準備開啟 -----
        if x is None:                       # 網頁還沒偵測到滑鼠移動過
            state["msg"] = config["no_pos"]
            return

        # 步驟 1:如果之前停止過(而且腳本沒有設定 RELOAD 0),先重新讀取腳本。
        # 第一次啟動時不需要,因為剛讀過。
        if state["need_reload"]:
            if not reload_script():
                # 讀取失敗:不啟動,保留舊版腳本,need_reload 維持 True,
                # 所以修好腳本後再按一次開關鍵,就會再次嘗試讀取
                state["msg"] = "腳本讀取失敗,請查看終端機"
                return
            state["need_reload"] = False

        # 步驟 2:檢查必要的位置是否已記錄(用的是剛讀進來的新設定)
        for name, msg in config["require"].items():
            if name not in state["points"]:
                state["msg"] = msg
                return

        # 步驟 3:記錄角色位置並開始
        state["main"] = (x, y)
        state["on"] = True
        state["msg"] = fill(config["start"], x, y)
        log_print(f"{stamp()} [{config['hotkey']}] ON")
    else:
        # ----- 目前是開啟 → 停止(只中斷,不讀檔) -----
        state["on"] = False
        state["main"] = None                # 停止時清除記錄的位置
        state["msg"] = config["stop"]
        # RELOAD 為 1 才需要在下次開始時重新讀取;為 0 就直接續跑,不讀檔
        state["need_reload"] = config["reload"]
        log_print(f"{stamp()} [{config['hotkey']}] OFF")


def macro_point(name, x, y):
    """按下 POINT 指定的按鍵(例如 F9)時呼叫,記錄命名的位置"""
    if x is None:
        state["msg"] = config["no_pos"]
        return
    state["points"][name] = (x, y)
    # 找出這個位置對應的提示訊息
    msg = next((m for _, n, m in config["points"] if n == name), "")
    state["msg"] = fill(msg, x, y)


# =====================================================================
#  注入到網頁裡的 JavaScript(在瀏覽器內執行,負責偵測按鍵與顯示提示框)
# =====================================================================
INIT_JS = """
(() => {
  // 只在最上層頁面執行,不要裝進 iframe 裡
  if (window.top !== window) return;
  const CFG = window.__MACRO_CFG;      // Python 傳來的設定(快捷鍵、提示文字)
  let lastX = null, lastY = null;      // 記住滑鼠最後的位置

  // ----- 建立畫面上方中間的提示框 -----
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;top:8px;left:50%;transform:translateX(-50%);'
    + 'z-index:2147483647;text-align:center;'
    + 'background:rgba(0,0,0,.75);color:#fff;font:14px sans-serif;'
    + 'padding:6px 10px;border-radius:6px;pointer-events:none;line-height:1.5;';

  const status = document.createElement('div');    // 第一行:狀態文字(會變動)
  const hint = document.createElement('div');      // 第二行:操作提示(固定)
  hint.textContent = CFG.hint;
  box.append(status, hint);

  // 沒有文字的行不顯示;兩行都沒文字時整個框隱藏
  const refresh = () => {
    status.style.display = status.textContent ? 'block' : 'none';
    hint.style.display = hint.textContent ? 'block' : 'none';
    box.style.display = (status.textContent || hint.textContent) ? 'block' : 'none';
  };

  // 由 Python 呼叫(page.evaluate),用來更新提示框,
  // 同時更新快捷鍵、提示文字、POINT 按鍵(腳本重新讀取後會用到)
  window.__macroRender = (r) => {
    if (!r) return;
    if (r.hotkey !== undefined) CFG.hotkey = r.hotkey;
    if (r.points !== undefined) CFG.points = r.points;
    if (r.hint !== undefined) hint.textContent = r.hint;
    status.textContent = r.msg || '';
    box.style.background = r.on ? 'rgba(0,140,0,.85)' : 'rgba(0,0,0,.75)';  // 開啟=綠色
    refresh();
  };
  refresh();

  // 把提示框放進網頁(網頁還沒載入完就等載入完再放)
  const attach = () => document.documentElement.appendChild(box);
  if (document.documentElement) attach();
  else document.addEventListener('DOMContentLoaded', attach);

  // 持續記錄滑鼠位置
  window.addEventListener('mousemove', e => { lastX = e.clientX; lastY = e.clientY; }, true);

  // 偵測鍵盤:按下開關鍵或 POINT 的按鍵時,通知 Python
  window.addEventListener('keydown', e => {
    const isToggle = e.key === CFG.hotkey;                    // 是不是開關鍵
    const point = CFG.points.find(p => p.key === e.key);      // 是不是 POINT 的按鍵
    if (!isToggle && !point) return;                          // 都不是就不處理
    e.preventDefault();                                       // 不讓遊戲收到這個按鍵
    if (e.repeat) return;                                     // 按住不放時不要連續觸發
    try {
      // macro_toggle / macro_point 是 Python 提供給網頁呼叫的函式。
      // 不需要等回傳值,所以只管送出;.catch 避免出錯時跳警告。
      if (isToggle) window.macro_toggle(lastX, lastY).catch(() => {});
      else window.macro_point(point.name, lastX, lastY).catch(() => {});
    } catch (err) {}
  }, true);
})();
"""


# =====================================================================
#  連線到共用的 Edge
# =====================================================================
def connect_edge(p):
    """連到共用的 Edge。如果還沒有人啟動,就自己啟動一個(使用共用的 game_profile)。
       這樣多個腳本可以共用同一個 Edge 程序,也就共用同一份登入資料。"""
    # 第一步:試著連線,連得上就代表 Edge 已經在執行
    try:
        return p.chromium.connect_over_cdp(CDP_URL)
    except Exception:
        pass

    # 第二步:連不上,代表沒人啟動過,自己來啟動
    log_print("尚未有共用的 Edge,正在啟動...")
    flags = 0
    if sys.platform == "win32":
        # 讓 Edge 獨立運作,這支腳本結束時 Edge 不會跟著被關閉
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([
        EDGE_EXE,
        f"--remote-debugging-port={CDP_PORT}",     # 開放程式控制
        f"--user-data-dir={PROFILE_DIR}",          # 使用共用的資料夾
        "--disable-background-timer-throttling",   # 以下三項:避免視窗在背景時被降速
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    ], creationflags=flags)

    # 第三步:等 Edge 啟動完成(每 0.5 秒試一次,最多 20 秒)
    for _ in range(40):
        time.sleep(0.5)
        try:
            return p.chromium.connect_over_cdp(CDP_URL)
        except Exception:
            pass
    return None                                    # 等太久還是連不上


def open_window(browser, context):
    """在共用的 Edge 裡開一個獨立的新視窗,並確實拿到「自己開的那一個」。
       做法:建立視窗時 Edge 會回傳一個唯一編號(targetId),
       再逐一比對每個頁面的編號,避免誤抓到另一個腳本的視窗。
       失敗的話退回「開新分頁」。"""
    try:
        session = browser.new_browser_cdp_session()
        # newWindow=True 代表要開成獨立視窗,不是分頁
        target_id = session.send(
            "Target.createTarget", {"url": "about:blank", "newWindow": True}
        )["targetId"]

        for _ in range(50):                         # 最多等約 5 秒
            for pg in context.pages:
                try:
                    cdp = context.new_cdp_session(pg)
                    tid = cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                    cdp.detach()
                except Exception:
                    continue
                if tid == target_id:                # 編號相同 → 就是自己開的視窗
                    return pg
            time.sleep(0.1)
            session.send("Browser.getVersion")      # 往返一次,讓事件有機會處理
    except Exception:
        pass
    return context.new_page()                       # 退而求其次:開新分頁


def page_is_taken(pg):
    """檢查這個頁面是否已經被其他腳本裝過功能(有設定物件就代表被用過了)"""
    try:
        return bool(pg.evaluate("() => !!window.__MACRO_CFG"))
    except Exception:
        return False


# =====================================================================
#  主程式
# =====================================================================
def main():
    global config, LOG_FILE        # 要修改全域變數,需要先宣告

    # ----- 1. 檢查有沒有指定腳本 -----
    # sys.argv 是命令列的參數:argv[0]是程式名,argv[1]是腳本檔名
    if len(sys.argv) < 2:
        print("請指定要使用的腳本,例如:")
        print("  python ..\\..\\game_macro.py macro_script_1.txt")
        sys.exit(1)

    # 腳本路徑:相對路徑以「目前所在的資料夾」為準,
    # 也就是批次檔 cd 進去的腳本資料夾,所以直接寫腳本檔名就找得到。
    # resolve() 會把它轉成完整路徑,之後 log 也能放在同一個資料夾。
    script_path = Path(sys.argv[1]).resolve()

    # ----- 2. 讀取腳本(格式錯誤會在這裡就停下來並指出哪一行)-----
    try:
        config, steps = load_script(script_path)
    except FileNotFoundError:
        print(f"找不到腳本檔:{script_path}")
        sys.exit(1)
    except ValueError as e:
        print(f"腳本錯誤:{e}")
        sys.exit(1)
    SCRIPT["path"] = script_path           # 記住腳本位置,之後重新讀取時要用
    SCRIPT["steps"] = steps                # 目前使用的動作清單

    # ----- 3. 開啟記錄檔 -----
    # log 放在腳本所在的資料夾,檔名與腳本同名(例如 macro_script_3.log),用附加方式寫入
    log_path = script_path.parent / (script_path.stem + ".log")
    LOG_FILE = open(log_path, "a", encoding="utf-8")
    print_banner(script_path, "啟動")      # 啟動訊息 + 腳本裡 INFO 寫的說明文字

    # ----- 4. 告訴 Windows:執行期間不要睡眠、不要關螢幕 -----
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)

    # ----- 5. 準備要傳給網頁的設定 -----
    page_cfg = {
        "hotkey": config["hotkey"],
        "hint": config["hint"],
        "points": [{"key": k, "name": n} for k, n, _ in config["points"]],
    }
    # 轉成一行 JavaScript:window.__MACRO_CFG = {...};
    cfg_js = "window.__MACRO_CFG = " + json.dumps(page_cfg, ensure_ascii=False) + ";"

    # ----- 6. 連線瀏覽器、開視窗、載入遊戲 -----
    with sync_playwright() as p:
        # 取得啟動鎖:如果另一個腳本正在連線 / 開視窗,這裡會排隊等它完成。
        # 連線與開視窗完成後馬上放開,所以之後各腳本可以同時運行。
        lock = acquire_start_lock()
        try:
            browser = connect_edge(p)
            if browser is None:
                log_print("無法連線到 Edge。請先關閉所有使用 game_profile 的 Edge 視窗後再試")
                LOG_FILE.close()
                sys.exit(1)

            context = browser.contexts[0]               # Edge 的預設環境(含登入資料)
            page = open_window(browser, context)        # 這個腳本專屬的獨立視窗

            # 防護:萬一拿到的視窗已被其他腳本使用,就改開新分頁
            if page_is_taken(page):
                log_print("取得的視窗已被其他腳本使用,改開新分頁")
                page = context.new_page()
        finally:
            release_start_lock(lock)                    # 不論成功失敗,都要放開鎖

        # 把 Python 函式「借」給網頁呼叫(網頁裡可用 window.macro_toggle(...))
        page.expose_function("macro_toggle", macro_toggle)
        page.expose_function("macro_point", macro_point)
        # 每次網頁載入(包括重新整理)都自動執行這段 JavaScript
        page.add_init_script(cfg_js + INIT_JS)
        page.goto(GAME_URL)                             # 前往遊戲網址

        print("請在新開的視窗中登入並選角色。進入遊戲後,依畫面提示操作。")
        print("結束腳本:在終端機按 Ctrl+C,或關閉該視窗。")

        # ----- 7. 主迴圈:不斷檢查是否開啟,開啟就執行動作 -----
        # 注意:腳本的重新讀取是在 macro_toggle 裡(按 F8 開始時)處理的,
        #       所以這裡每一輪都從 SCRIPT["steps"] 取得「目前最新」的動作清單。
        try:
            while True:
                if state["on"]:
                    run_steps(page, SCRIPT["steps"])    # 執行一輪腳本動作
                else:
                    page.wait_for_timeout(100)          # 關閉時每 0.1 秒檢查一次
                    push_status(page)                   # 同時維持提示框的顯示
        except ScriptExit:
            log_print(f"{stamp()} 腳本執行完畢,結束程式")
        except KeyboardInterrupt:                       # 在 cmd 按 Ctrl+C
            log_print(f"{stamp()} 已手動停止腳本")
        except Exception:                               # 其他情況,通常是視窗被關閉
            log_print(f"{stamp()} 視窗已關閉,腳本結束")
        finally:
            # 不論怎麼結束,都會做的收尾工作
            try:
                page.close()                        # 只關自己的視窗,不影響共用的 Edge 與其他腳本
            except Exception:
                pass
            if LOG_FILE:
                LOG_FILE.close()


# 這段的意思:只有「直接執行這個檔案」時才呼叫 main()
if __name__ == "__main__":
    main()