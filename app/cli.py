"""Ask from the terminal, no Telegram needed.

    python -m app.cli "Which outlet did best last month?"
    python -m app.cli            # interactive, keeps follow-up context
"""
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from .agent import handle
from .answer import Answer


def show(q: str):
    r = handle("cli", q)
    import html, re
    print(html.unescape(re.sub(r"</?(b|i|pre|code)>", "", r.text)))
    if r.export and r.answers:
        from .exporter import to_docx, to_pdf
        print("\nSaved:", (to_pdf if r.export == "pdf" else to_docx)(r.answers, q))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        show(" ".join(sys.argv[1:]))
    else:
        while True:
            try:
                q = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if q:
                show(q)
