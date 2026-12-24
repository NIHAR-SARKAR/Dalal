"""Used in place of Playwright's own hook, which packs its driver of about 50 MB.

The program would unpack that at every start. `dalal.browser.driver` fetches it when it is needed.
"""

datas: list[tuple[str, str]] = []
