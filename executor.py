import json
import logging
import asyncio
import re
from typing import List, Dict, Any, Union, Optional
from pydantic import ValidationError
from schema import ActionRequest, SingleAction, Observation, InteractiveElement
from controller import PlaywrightController
from playwright.async_api import Error as PlaywrightError

logger = logging.getLogger("playcontrol.executor")

class PlaywrightExecutor:
    """
    Execution Loop Manager for structured LLM action requests.
    Handles parsing, strict validation, execution with retries,
    fallback selector resolution, state capture, and structured observation generation.
    """
    def __init__(self, controller: PlaywrightController, max_retries: int = 2, retry_delay: float = 1.0):
        self.controller = controller
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    async def execute(self, raw_request: Union[str, Dict[str, Any]]) -> Observation:
        """
        Main entrypoint. Receives raw JSON action (as string or dict),
        validates, runs, captures browser state, and returns structured observation.
        """
        errors = []
        action_req = None
        
        # 1. Receive and Parse / Validate JSON
        try:
            if isinstance(raw_request, str):
                parsed_json = json.loads(raw_request)
            else:
                parsed_json = raw_request
                
            action_req = ActionRequest.model_validate(parsed_json)
        except json.JSONDecodeError as e:
            errors.append(f"Invalid JSON format: {str(e)}")
        except ValidationError as e:
            errors.append(f"Validation Error: {str(e)}")
        except Exception as e:
            errors.append(f"Unexpected parsing/validation error: {str(e)}")

        # If parsing or validation failed, capture current state and return with errors
        if action_req is None:
            return await self._create_observation(errors=errors)

        # 2. Extract Single actions or Batch actions list
        actions_to_run = []
        if action_req.actions:
            actions_to_run = action_req.actions
        else:
            actions_to_run = [
                SingleAction(
                    action=action_req.action,
                    target=action_req.target,
                    args=action_req.args or {}
                )
            ]

        # 3. Execute actions sequentially
        for action in actions_to_run:
            action_error = await self._run_action_with_retry(action)
            if action_error:
                errors.append(action_error)
                # Halt execution on the first error in a batch
                break

        # 4. Capture browser state & return structured observation
        return await self._create_observation(errors=errors)

    async def _run_action_with_retry(self, action: SingleAction) -> Optional[str]:
        """
        Executes a single action with retries and timeout safety.
        Returns an error string if execution failed, or None if successful.
        """
        action_type = action.action
        target = action.target or ""
        args = action.args or {}

        for attempt in range(self.max_retries + 1):
            try:
                if action_type == "goto":
                    await self.controller.goto(target)
                elif action_type == "click":
                    await self.controller.click(target)
                elif action_type == "type":
                    text = args.get("text", "")
                    await self.controller.type(target, text)
                elif action_type == "press":
                    await self.controller.press(target)
                elif action_type == "screenshot":
                    await self.controller.screenshot()
                elif action_type == "extract":
                    # Extract maps to sub-extraction methods
                    # Check if target is custom extraction type, else treat as get_text
                    if target == "dom_snapshot":
                        await self.controller.get_dom_snapshot()
                    elif target == "visible_elements":
                        await self.controller.get_visible_elements()
                    elif target == "network_log":
                        # network logs are already saved, but we can call it to flush/capture
                        self.controller.get_network_log()
                    else:
                        await self.controller.get_text(target)
                
                # If we get here, execution succeeded!
                return None
                
            except PlaywrightError as e:
                # Playwright-specific action timeouts, selector missing, etc.
                err_msg = f"Playwright error during '{action_type}' on '{target}' (attempt {attempt + 1}/{self.max_retries + 1}): {str(e)}"
                logger.warning(err_msg)
                if attempt == self.max_retries:
                    return f"Action '{action_type}' on '{target}' failed: {str(e)}"
                await asyncio.sleep(self.retry_delay)
                
            except Exception as e:
                # Other runtime failures
                err_msg = f"Unexpected error during '{action_type}' (attempt {attempt + 1}/{self.max_retries + 1}): {str(e)}"
                logger.error(err_msg)
                if attempt == self.max_retries:
                    return f"Action '{action_type}' failed with unexpected error: {str(e)}"
                await asyncio.sleep(self.retry_delay)

    async def _create_observation(self, errors: List[str]) -> Observation:
        """
        Creates a structured Observation object from the current browser state.
        Ensures errors are populated, details are extracted cleanly, and logs are cleared.
        """
        # If the page hasn't been initialized yet (e.g. controller.start() not called), return empty observation
        if not self.controller.page:
            return Observation(
                url="",
                title="",
                visible_text="",
                interactive_elements=[],
                console_logs=[],
                network_logs=[],
                screenshot_path="",
                errors=errors + ["Browser page not initialized."]
            )

        try:
            # 1. URL and Title
            url = self.controller.get_url()
            try:
                title = await self.controller.page.title()
            except Exception as e:
                title = ""
                errors.append(f"Failed to fetch page title: {str(e)}")

            # 2. Clean visible text (innerText)
            try:
                raw_text = await self.controller.page.locator("body").inner_text()
                # Clean up double/triple spaces and empty lines
                visible_text = re.sub(r"\s+", " ", raw_text).strip()
            except Exception as e:
                visible_text = ""
                errors.append(f"Failed to extract visible text: {str(e)}")

            # 3. Interactive elements
            try:
                raw_elements = await self.controller.get_visible_elements()
                interactive_elements = []
                for el in raw_elements:
                    if "error" in el:
                        errors.append(el["error"])
                        continue
                    interactive_elements.append(
                        InteractiveElement(
                            type=el.get("type", "unknown"),
                            text=el.get("text", ""),
                            selector=el.get("selector", ""),
                            role=el.get("role", ""),
                            attributes=el.get("attributes") or {}
                        )
                    )
            except Exception as e:
                interactive_elements = []
                errors.append(f"Failed to extract interactive elements: {str(e)}")

            # 4. Console and Network logs (flushed from buffer)
            console_logs = self.controller.get_console_logs()
            network_logs = self.controller.get_network_log()

            # 5. Screenshot path
            try:
                screenshot_path = await self.controller.screenshot()
            except Exception as e:
                screenshot_path = ""
                errors.append(f"Failed to capture screenshot: {str(e)}")

        except Exception as e:
            # General state extraction failure
            url = self.controller.get_url() if self.controller.page else ""
            title = ""
            visible_text = ""
            interactive_elements = []
            console_logs = []
            network_logs = []
            screenshot_path = ""
            errors.append(f"Fatal observation state extraction error: {str(e)}")

        return Observation(
            url=url,
            title=title,
            visible_text=visible_text,
            interactive_elements=interactive_elements,
            console_logs=console_logs,
            network_logs=network_logs,
            screenshot_path=screenshot_path,
            errors=errors
        )
