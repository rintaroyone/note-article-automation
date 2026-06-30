from pathlib import Path
from playwright.sync_api import sync_playwright

STATE_PATH = Path("data/note_session/note_auth.json")

def main() -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        page.goto("https://note.com/", wait_until="domcontentloaded")

        print("ブラウザで note に手動ログインしてください。")
        print("ログイン後、note のトップまたはマイページが開いた状態で Enter を押してください。")
        input()

        context.storage_state(path=str(STATE_PATH))
        print(f"保存しました: {STATE_PATH}")

        browser.close()

if __name__ == "__main__":
    main()
