# Playwright Browser Automation Subsystem

An agent-safe, structured, and deterministic browser execution backend intended to act as the tool execution layer for reasoning models (e.g., **DeepSeek Flash V4**). 

The controller serves as the **only** interface to the browser, translating structured JSON actions from the LLM into concrete Playwright actions, handling errors gracefully, and returning a strict, rich observation schema.

---

## 🏗️ System Architecture

```mermaid
graph TD
    Agent[DeepSeek Flash V4 Agent] -->|Sends strict JSON actions| Loop[Execution Loop Manager]
    Loop -->|Validates Schemas| Schema[Pydantic Validation Layer]
    Schema -->|Validated Single or Batch Actions| Controller[PlaywrightController]
    Controller -->|Executes safely via Async API| Browser[Chromium Browser Runtime]
    Browser -->|Captures State| State[State Extraction Layer]
    State -->|Pruned DOM, Cleaned Text, Visual Elements, Logs| Loop
    Loop -->|Returns Structured Observation| Agent
```

---

## 📁 Project Structure

All files are located in the workspace root:

*   [`controller.py`](file:///home/Dhruv/Documents/Projects/playcontrol/controller.py) - Contains the [`PlaywrightController`](file:///home/Dhruv/Documents/Projects/playcontrol/controller.py#L8) class, implementing safe async browser interaction, event logging, and fuzzy selector resolution.
*   [`schema.py`](file:///home/Dhruv/Documents/Projects/playcontrol/schema.py) - Contains Pydantic models for incoming actions ([`SingleAction`](file:///home/Dhruv/Documents/Projects/playcontrol/schema.py#L5), [`ActionRequest`](file:///home/Dhruv/Documents/Projects/playcontrol/schema.py#L67)) and outgoing observations ([`Observation`](file:///home/Dhruv/Documents/Projects/playcontrol/schema.py#L107)).
*   [`executor.py`](file:///home/Dhruv/Documents/Projects/playcontrol/executor.py) - Contains the [`PlaywrightExecutor`](file:///home/Dhruv/Documents/Projects/playcontrol/executor.py#L13) class which manages the execution loop, handles retries, sequentially executes batch actions, halts on error, and builds observations.
*   [`test_controller.py`](file:///home/Dhruv/Documents/Projects/playcontrol/test_controller.py) - Unit and integration tests verifying schema validation, navigation, fallback selector resolution, overlay handling, and execution loops.
*   [`test_page.html`](file:///home/Dhruv/Documents/Projects/playcontrol/test_page.html) - A local, static HTML page loaded with interactive buttons, forms, script logs, and overlays used for offline-first testing.

---

## 🧠 Design Decisions & Reliability Mechanisms

### 1. Robust Selector Resolution (`_resolve_locator`)
To prevent the agent from getting stuck due to minor UI variations, the resolver searches for selectors using a cascading priority order:
1.  **Direct Selector:** Evaluates standard selectors (`css=...`, `xpath=...`, `text=...`, `role=...`) if a prefix exists.
2.  **Text Selectors:** Attempts `text={target}` (matches case-insensitive substrings).
3.  **Role Locators:** Iterates through common roles (`button`, `link`, `textbox`, `checkbox`, `tab`, `combobox`) looking for matching labels.
4.  **CSS/XPath Selectors:** Falls back to parsing target as a CSS path or matches attributes via XPath.
5.  **Fuzzy State Matching:** If all direct and fallback locator matches fail, the system extracts all visible interactive elements on the page, computes a relevance match score against text, name, placeholder, test-id, and tag attributes, and evaluates the best-matching element's auto-generated unique selector.

### 2. Modal Overlay & Interception Resolution
When standard click events fail due to overlays (like cookie banners or modal backdrops) or because the target element is not clickable, standard Playwright scripts block and timeout. The [`PlaywrightController.click`](file:///home/Dhruv/Documents/Projects/playcontrol/controller.py#L240) method intercepts these failures and dispatches a synthetic DOM `click` event directly to the node (`dispatch_event("click")`). This bypasses coordinate hit-testing entirely and ensures the event handler fires.

### 3. State Extraction & Token Optimization
*   **DOM Snapshot Pruning:** [`PlaywrightController.get_dom_snapshot`](file:///home/Dhruv/Documents/Projects/playcontrol/controller.py#L282) executes an in-page script that strips script tags, CSS styles, metadata, hidden nodes, empty containers, and SVG path elements, returning a clean layout tree representation to fit into LLM contexts.
*   **Interactive Elements Discovery:** Finds all focusable/interactive controls (`a`, `button`, `input`, `textarea`, `select`, and nodes with ARIA roles), generating optimal, unique selectors for the model to use in subsequent steps.

### 4. Deterministic Batch Execution & Halting
The execution loop in [`PlaywrightExecutor.execute`](file:///home/Dhruv/Documents/Projects/playcontrol/executor.py#L21) processes batches sequentially. If any action fails, execution halts immediately. The current state at the point of failure is captured, the traceback error is appended to the `errors` list, and the observation is returned. This prevents cascading side-effects from execution errors.
