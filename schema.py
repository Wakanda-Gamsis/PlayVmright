from typing import List, Dict, Any, Union, Literal, Optional
from pydantic import BaseModel, Field, model_validator
import urllib.parse

class SingleAction(BaseModel):
    """
    A single browser action to be executed by the controller.
    """
    action: Literal["goto", "click", "type", "press", "extract", "screenshot"]
    target: Optional[str] = None
    args: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_action_args(self) -> 'SingleAction':
        action = self.action
        target = self.target
        args = self.args

        # Goto action requires a valid URL in target
        if action == "goto":
            if not target:
                raise ValueError("action 'goto' requires a target (URL)")
            parsed = urllib.parse.urlparse(target)
            if not parsed.scheme or parsed.scheme not in ["http", "https", "file"]:
                raise ValueError(f"action 'goto' requires a valid absolute URL (got: {target})")

        # Click requires a selector target
        elif action == "click":
            if not target:
                raise ValueError("action 'click' requires a target (selector)")

        # Type requires a selector target and a text argument
        elif action == "type":
            if not target:
                raise ValueError("action 'type' requires a target (selector)")
            if "text" not in args:
                raise ValueError("action 'type' requires a 'text' argument in args")
            if not isinstance(args["text"], str):
                raise ValueError("action 'type' arg 'text' must be a string")

        # Press requires a key (either in target or in args)
        elif action == "press":
            # If target is missing, check if key is in args
            key = target or args.get("key")
            if not key:
                raise ValueError("action 'press' requires a key (specified in target or args.key)")
            # Normalize target to be the key
            if not target:
                self.target = str(key)

        # Extract can have an optional target or use type in args
        elif action == "extract":
            # Valid extraction targets/types:
            # dom_snapshot, visible_elements, network_log, or a selector for text extraction
            pass

        # Screenshot does not require target
        elif action == "screenshot":
            pass

        return self


class ActionRequest(BaseModel):
    """
    Wrapper schema that accepts either a single action or a list of batch actions.
    """
    action: Optional[Literal["goto", "click", "type", "press", "extract", "screenshot"]] = None
    target: Optional[str] = None
    args: Dict[str, Any] = Field(default_factory=dict)
    actions: Optional[List[SingleAction]] = None

    @model_validator(mode="after")
    def validate_single_or_batch(self) -> 'ActionRequest':
        if self.actions is not None:
            # Batch actions mode
            if self.action is not None or self.target is not None:
                raise ValueError("Cannot provide both 'actions' (batch) and single action fields ('action'/'target').")
            if not self.actions:
                raise ValueError("'actions' list cannot be empty.")
        else:
            # Single action mode
            if self.action is None:
                raise ValueError("Must provide either 'action' or 'actions'.")
            
            # Create a single action to run validation on it
            # This triggers the SingleAction validator
            SingleAction(action=self.action, target=self.target, args=self.args)

        return self


class InteractiveElement(BaseModel):
    """
    Structured representation of an interactive element found on the page.
    """
    type: str
    text: str
    selector: str
    role: str
    attributes: Dict[str, Any] = Field(default_factory=dict)


class Observation(BaseModel):
    """
    Structured observation returned back to the LLM agent after execution.
    """
    url: str
    title: str
    visible_text: str
    interactive_elements: List[InteractiveElement] = Field(default_factory=list)
    console_logs: List[Dict[str, Any]] = Field(default_factory=list)
    network_logs: List[Dict[str, Any]] = Field(default_factory=list)
    screenshot_path: str = ""
    errors: List[str] = Field(default_factory=list)
