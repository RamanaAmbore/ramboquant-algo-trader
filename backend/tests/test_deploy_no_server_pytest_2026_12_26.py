"""#47/#32: the post-deploy metrics capture never runs the test suite on the server."""
from pathlib import Path


def test_deploy_metrics_capture_does_not_run_pytest_on_the_server():
    src = Path("webhook/deploy.sh").read_text()
    call = src[src.index('scripts/capture_metrics.py"'):]
    call = call[:call.index("&& echo")]
    assert "--with-test-times" not in call and "--with-coverage" not in call
