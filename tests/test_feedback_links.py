import html
import re
from urllib.parse import parse_qs, urlparse

from cortai import __version__


def test_footer_links_open_github_issue_forms_prefilled():
    from cortai import app as app_module
    app_module.app.config["TESTING"] = True
    page = app_module.app.test_client().get("/").get_data(as_text=True)

    links = [html.unescape(h) for h in re.findall(r'href="(https://github\.com/julianleno/cortai/issues/new\?[^"]+)"', page)]
    queries = {parse_qs(urlparse(link).query)["template"][0]: parse_qs(urlparse(link).query) for link in links}

    assert set(queries) == {"bug_report.yml", "feature_request.yml"}
    assert f"Cortaí {__version__}" in queries["bug_report.yml"]["versoes"][0]
    assert queries["bug_report.yml"]["so"][0]
