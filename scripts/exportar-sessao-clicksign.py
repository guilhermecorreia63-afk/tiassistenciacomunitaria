#!/usr/bin/env python3
"""Exporta a sessao autenticada do Clicksign para uso no GitHub Secret CLICKSIGN_STORAGE_STATE."""

from pathlib import Path
from playwright.sync_api import sync_playwright

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "storage_state_clicksign.json"


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        page.goto("https://app.clicksign.com/signin", wait_until="domcontentloaded")
        print("\nFaça login manualmente na Clicksign (resolva 2FA/CAPTCHA se aparecer).")
        input("Quando já estiver dentro do painel, pressione ENTER aqui para exportar a sessão... ")
        context.storage_state(path=str(OUTPUT_PATH))
        browser.close()
    print(f"\nSessão exportada em: {OUTPUT_PATH}")
    print("Copie TODO o conteúdo desse arquivo para o GitHub Secret: CLICKSIGN_STORAGE_STATE")
    print("IMPORTANTE: NÃO faça commit desse arquivo e apague-o após colar no Secret!")


if __name__ == "__main__":
    main()
