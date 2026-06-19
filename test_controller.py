import os
import pytest
import json
from pydantic import ValidationError
from schema import ActionRequest, SingleAction, Observation
from controller import PlaywrightController
from executor import PlaywrightExecutor

# ==========================================
# SCHEMA & VALIDATION TESTS
# ==========================================

def test_action_schema_validation():
    # Valid goto action
    action = SingleAction(action="goto", target="https://example.com")
    assert action.action == "goto"
    assert action.target == "https://example.com"

    # Valid click action
    action = SingleAction(action="click", target="text=Login")
    assert action.action == "click"

    # Valid type action
    action = SingleAction(action="type", target="input#username", args={"text": "hello"})
    assert action.action == "type"
    assert action.args["text"] == "hello"

    # Valid press action
    action = SingleAction(action="press", target="Enter")
    assert action.action == "press"
    assert action.target == "Enter"


def test_batch_schema_validation():
    # Batch action
    req = ActionRequest(
        actions=[
            {"action": "goto", "target": "https://example.com"},
            {"action": "click", "target": "button.submit"}
        ]
    )
    assert req.actions is not None
    assert len(req.actions) == 2
    assert req.actions[0].action == "goto"
    assert req.actions[1].action == "click"


def test_invalid_schema_validation():
    # Missing target for goto
    with pytest.raises(ValidationError):
        SingleAction(action="goto")

    # Missing text for type
    with pytest.raises(ValidationError):
        SingleAction(action="type", target="input")

    # Invalid URL scheme
    with pytest.raises(ValidationError):
        SingleAction(action="goto", target="invalid_url_no_scheme")

    # Both batch actions and single fields provided
    with pytest.raises(ValidationError):
        ActionRequest(
            action="goto",
            target="https://example.com",
            actions=[{"action": "click", "target": "button"}]
        )

# ==========================================
# INTEGRATION TESTS (REQUIRES BROWSER)
# ==========================================

@pytest.fixture
def test_page_url():
    current_dir = os.path.dirname(os.path.abspath(__file__))
    return f"file://{os.path.join(current_dir, 'test_page.html')}"


@pytest.mark.asyncio
async def test_navigation_and_observation(test_page_url):
    async with PlaywrightController(headless=True) as controller:
        executor = PlaywrightExecutor(controller)
        
        # Action: Go to local HTML test page
        req = {"action": "goto", "target": test_page_url}
        obs = await executor.execute(req)
        
        assert not obs.errors
        assert obs.url == test_page_url
        assert obs.title == "Test Page for Playwright Controller"
        assert "Playwright Controller Test Page" in obs.visible_text
        
        # Verify console logs captured from test page script
        console_texts = [log["text"] for log in obs.console_logs]
        assert "Hello from test page console!" in console_texts
        
        # Verify screenshot generated
        assert os.path.exists(obs.screenshot_path)
        assert os.path.getsize(obs.screenshot_path) > 0
        
        # Clean up screenshot
        if os.path.exists(obs.screenshot_path):
            os.remove(obs.screenshot_path)


@pytest.mark.asyncio
async def test_selector_resolution_and_fallback(test_page_url):
    async with PlaywrightController(headless=True) as controller:
        executor = PlaywrightExecutor(controller)
        await executor.execute({"action": "goto", "target": test_page_url})
        
        # 1. Type into username using placeholder fuzzy match
        obs = await executor.execute({
            "action": "type",
            "target": "Enter username",
            "args": {"text": "agent_test_user"}
        })
        assert not obs.errors
        
        # 2. Click using role/text button search fallback
        obs = await executor.execute({
            "action": "click",
            "target": "Submit Form"
        })
        assert not obs.errors
        
        # 3. Assert form submission triggered JS change in paragraph
        assert "Submitted: agent_test_user" in obs.visible_text


@pytest.mark.asyncio
async def test_click_overlay_resolution(test_page_url):
    async with PlaywrightController(headless=True) as controller:
        executor = PlaywrightExecutor(controller)
        await executor.execute({"action": "goto", "target": test_page_url})
        
        # Trigger the blocking overlay via page evaluation
        await controller.page.evaluate("showOverlay()")
        
        # Under normal conditions, clicking "Click Me" would fail or block
        # Test clicking it. The controller click handles intercepted/blocked click check and succeeds
        obs = await executor.execute({
            "action": "click",
            "target": "Click Me"
        })
        assert not obs.errors
        
        # Verify action happened (text on button changes on click)
        # Using fuzzy text extractor on DOM or checking body content
        assert "Clicked!" in obs.visible_text


@pytest.mark.asyncio
async def test_execution_manager_batch_and_error(test_page_url):
    async with PlaywrightController(headless=True) as controller:
        executor = PlaywrightExecutor(controller)
        
        # 1. Batch Execution
        batch_req = {
            "actions": [
                {"action": "goto", "target": test_page_url},
                {"action": "type", "target": "#username", "args": {"text": "batch_user"}},
                {"action": "click", "target": "button:has-text('Submit Form')"}
            ]
        }
        obs = await executor.execute(batch_req)
        assert not obs.errors
        assert "Submitted: batch_user" in obs.visible_text
        
        # 2. Sequential Failure Halting
        bad_batch_req = {
            "actions": [
                {"action": "click", "target": "non-existent-button"}, # Will fail
                {"action": "type", "target": "#username", "args": {"text": "should_not_run"}} # Should not run
            ]
        }
        obs = await executor.execute(bad_batch_req)
        assert len(obs.errors) > 0
        assert "non-existent-button" in obs.errors[0]
        
        # Verify the second action was indeed not run (username remains "batch_user")
        assert "Submitted: batch_user" in obs.visible_text
        assert "Submitted: should_not_run" not in obs.visible_text
