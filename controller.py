import os
import re
import time
import asyncio
from typing import List, Dict, Any, Optional
from playwright.async_api import async_playwright, Browser, BrowserContext, Page, Locator, Error as PlaywrightError

class PlaywrightController:
    """
    Structured, agent-safe browser automation controller wrapping Playwright.
    Acts as the deterministic execution backend.
    """
    def __init__(self, headless: bool = True, default_timeout_ms: int = 10000, workspace_dir: str = "."):
        self.headless = headless
        self.default_timeout = default_timeout_ms
        self.workspace_dir = os.path.abspath(workspace_dir)
        
        # Playwright resources
        self._playwright = None
        self._browser = None
        self._context = None
        self.page = None  # Exposed for internal logic, but LLM actions go through controller methods
        
        # State buffers
        self.console_logs: List[Dict[str, Any]] = []
        self.network_logs: List[Dict[str, Any]] = []

    async def start(self) -> 'PlaywrightController':
        """Start the browser context and initialize the page."""
        if self._playwright is not None:
            return self
            
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=self.headless,
            args=[
                "--disable-web-security",
                "--no-sandbox",
                "--disable-setuid-sandbox"
            ]
        )
        self._context = await self._browser.new_context(
            viewport={"width": 1280, "height": 720},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
        
        # Set default timeout for actions
        self._context.set_default_timeout(self.default_timeout)
        
        self.page = await self._context.new_page()
        self._setup_page_listeners(self.page)
        return self

    async def close(self) -> None:
        """Close browser resources cleanly."""
        if self._context:
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
            
        self._context = None
        self._browser = None
        self._playwright = None
        self.page = None

    async def __aenter__(self) -> 'PlaywrightController':
        return await self.start()

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    def _setup_page_listeners(self, page: Page) -> None:
        """Attaches logging and network monitoring hooks to the page."""
        page.on("console", self._handle_console)
        page.on("request", self._handle_request)
        page.on("response", self._handle_response)
        page.on("pageerror", self._handle_pageerror)
        # Handle popups/new pages automatically by listening to the context
        page.context.on("page", self._handle_new_page)

    def _handle_new_page(self, new_page: Page) -> None:
        """Switch controller focus to a new tab if one is opened."""
        self.page = new_page
        self._setup_page_listeners(new_page)

    def _handle_console(self, msg) -> None:
        self.console_logs.append({
            "timestamp": time.time(),
            "type": msg.type,
            "text": msg.text,
            "location": msg.location
        })

    def _handle_pageerror(self, err) -> None:
        self.console_logs.append({
            "timestamp": time.time(),
            "type": "error",
            "text": str(err),
            "location": "uncaught-page-error"
        })

    def _handle_request(self, request) -> None:
        # Ignore static resources to avoid cluttering network logs
        ignored_types = ["image", "stylesheet", "font", "media"]
        if request.resource_type in ignored_types:
            return
        self.network_logs.append({
            "timestamp": time.time(),
            "type": "request",
            "method": request.method,
            "url": request.url,
            "resource_type": request.resource_type
        })

    def _handle_response(self, response) -> None:
        ignored_types = ["image", "stylesheet", "font", "media"]
        if response.request.resource_type in ignored_types:
            return
        self.network_logs.append({
            "timestamp": time.time(),
            "type": "response",
            "status": response.status,
            "url": response.url,
            "resource_type": response.request.resource_type
        })

    # ==========================================
    # NAVIGATION METHODS
    # ==========================================

    async def goto(self, url: str) -> None:
        """Navigates to the specified URL and waits for page load."""
        await self.page.goto(url, wait_until="load", timeout=self.default_timeout)

    async def reload(self) -> None:
        """Reloads the current page."""
        await self.page.reload(wait_until="load", timeout=self.default_timeout)

    async def go_back(self) -> None:
        """Navigates back to the previous page."""
        await self.page.go_back(wait_until="load", timeout=self.default_timeout)

    # ==========================================
    # SELECTOR RESOLUTION & HELPER
    # ==========================================

    async def _resolve_locator(self, target: str, timeout_ms: Optional[int] = None) -> Locator:
        """
        Resolves a target selector with retry and fallback mechanics.
        Matches elements by text, accessibility roles, CSS, or XPath.
        If initial resolution fails, it matches against the visible interactive elements.
        """
        t_ms = timeout_ms or self.default_timeout
        prefixes = ("text=", "css=", "xpath=", "role=", "id=", "nth=", "visible=")
        has_prefix = any(target.startswith(p) for p in prefixes)
        
        candidates = []
        if has_prefix:
            candidates.append(self.page.locator(target))
            # Try converting text or other prefixed forms to simple text fallback if it fails
            plain = target.split("=", 1)[1] if "=" in target else target
            candidates.append(self.page.locator(f"text={plain}"))
            candidates.append(self.page.get_by_role("button", name=plain, exact=False))
            candidates.append(self.page.get_by_role("link", name=plain, exact=False))
        else:
            # Plain string selector order of priority
            # 1. Text match
            candidates.append(self.page.locator(f"text={target}"))
            # 2. Accessibility roles
            for role in ["button", "link", "textbox", "checkbox", "tab", "combobox"]:
                candidates.append(self.page.get_by_role(role, name=target, exact=False))
            # 3. CSS Selector
            try:
                candidates.append(self.page.locator(target))
            except Exception:
                pass
            # 4. XPath fallback
            escaped_target = target.replace("'", "\\'")
            candidates.append(self.page.locator(f"xpath=//*[contains(text(), '{escaped_target}')]"))
            candidates.append(self.page.locator(f"xpath=//*[@placeholder='{escaped_target}' or @name='{escaped_target}' or @id='{escaped_target}']"))

        errors = []
        for i, loc in enumerate(candidates):
            try:
                # Wait for element to be visible
                await loc.first.wait_for(state="visible", timeout=t_ms / 2)
                return loc.first
            except PlaywrightError as e:
                errors.append(f"Candidate {i} failed: {str(e)}")
                continue
        
        # Advanced Fallback: Extract interactive elements and substring-match properties
        try:
            elements = await self.get_visible_elements()
            target_lower = target.lower()
            best_match = None
            best_score = 0.0
            
            for el in elements:
                score = 0.0
                el_text = (el.get("text") or "").lower()
                el_sel = el.get("selector") or ""
                attrs = el.get("attributes") or {}
                el_id = (attrs.get("id") or "").lower()
                el_name = (attrs.get("name") or "").lower()
                el_placeholder = (attrs.get("placeholder") or "").lower()
                el_testid = (attrs.get("data-testid") or "").lower()
                
                if target_lower == el_text:
                    score = 10.0
                elif target_lower in el_text:
                    score = 5.0
                elif target_lower == el_id or target_lower == el_name or target_lower == el_testid:
                    score = 8.0
                elif target_lower == el_placeholder:
                    score = 7.0
                elif target_lower in el_sel.lower():
                    score = 4.0
                    
                if score > best_score:
                    best_score = score
                    best_match = el
                    
            if best_match and best_score >= 4.0:
                resolved_sel = best_match["selector"]
                loc = self.page.locator(resolved_sel)
                await loc.first.wait_for(state="visible", timeout=t_ms)
                return loc.first
        except Exception as e:
            errors.append(f"Fallback element matching failed: {str(e)}")
            
        raise PlaywrightError(f"Could not resolve target '{target}' after trying fallbacks. Errors: {'; '.join(errors)}")

    # ==========================================
    # INTERACTION METHODS
    # ==========================================

    async def click(self, target: str) -> None:
        """Clicks an element matching the target with overlay checking and fallback."""
        locator = await self._resolve_locator(target)
        try:
            # Use a slightly shorter timeout for initial click to fallback faster if blocked
            await locator.click(timeout=min(self.default_timeout, 5000))
        except PlaywrightError as e:
            # Handle modal overlays or intercepting elements blocking standard click
            if any(term in str(e).lower() for term in ["intercepted", "clickable", "timeout", "overlay"]):
                # Dispatch synthetic click event directly to the element to bypass overlays
                await locator.dispatch_event("click")
                return
            raise

    async def type(self, target: str, text: str) -> None:
        """Fills an input field matching the target with text."""
        locator = await self._resolve_locator(target)
        try:
            # fill() is faster, cleared automatically, and more stable than type()
            await locator.fill(text, timeout=self.default_timeout)
        except PlaywrightError:
            # Fallback for contenteditable or inputs refusing fill: focus, select all, delete, and type
            await locator.focus()
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.press("Backspace")
            await locator.type(text, timeout=self.default_timeout)

    async def press(self, key: str) -> None:
        """Simulates pressing a key (e.g. 'Enter', 'Escape') on the keyboard."""
        await self.page.keyboard.press(key)

    # ==========================================
    # EXTRACTION METHODS
    # ==========================================

    async def get_text(self, target: str) -> str:
        """Returns the inner text of the element matching the target."""
        locator = await self._resolve_locator(target)
        text = await locator.inner_text()
        return text.strip()

    async def get_dom_snapshot(self) -> Dict[str, Any]:
        """Returns a simplified, structured JSON representation of the DOM tree."""
        js_script = """
        () => {
            function pruneNode(node) {
                if (node.nodeType === Node.TEXT_NODE) {
                    const text = node.textContent.trim().replace(/\\s+/g, ' ');
                    if (text) {
                        return { type: 'text', text: text };
                    }
                    return null;
                }
                
                if (node.nodeType !== Node.ELEMENT_NODE) {
                    return null;
                }

                const tagName = node.tagName.toLowerCase();
                const ignoredTags = ['script', 'style', 'link', 'meta', 'noscript', 'svg', 'path', 'iframe', 'head'];
                if (ignoredTags.includes(tagName)) {
                    return null;
                }

                const style = window.getComputedStyle(node);
                if (style.display === 'none' || style.visibility === 'hidden') {
                    return null;
                }

                const attributes = {};
                const keptAttrs = ['id', 'class', 'href', 'src', 'placeholder', 'value', 'role', 'name', 'data-testid', 'aria-label'];
                for (const attr of keptAttrs) {
                    if (node.hasAttribute(attr)) {
                        attributes[attr] = node.getAttribute(attr);
                    }
                }

                const children = [];
                for (let child = node.firstChild; child; child = child.nextSibling) {
                    const pruned = pruneNode(child);
                    if (pruned) {
                        children.push(pruned);
                    }
                }

                if (children.length === 0 && Object.keys(attributes).length === 0 && !['input', 'img', 'textarea', 'button', 'a'].includes(tagName)) {
                    const text = (node.innerText || node.textContent || "").trim();
                    if (!text) {
                        return null;
                    }
                }

                if (children.length === 1 && children[0].type === 'text') {
                    return {
                        tag: tagName,
                        attributes: attributes,
                        text: children[0].text
                    };
                }

                const result = {
                    tag: tagName,
                    attributes: attributes
                };
                if (children.length > 0) {
                    result.children = children;
                }
                return result;
            }

            return pruneNode(document.body) || {};
        }
        """
        try:
            return await self.page.evaluate(js_script)
        except Exception as e:
            return {"error": f"Failed to extract DOM snapshot: {str(e)}"}

    async def get_visible_elements(self) -> List[Dict[str, Any]]:
        """Returns a list of visible, interactive elements on the page."""
        js_script = """
        () => {
            const elements = [];
            const candidates = document.querySelectorAll(
                'a, button, input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], [role="checkbox"], [role="radio"], [role="textbox"], [tabindex]'
            );
            
            function getSelector(el) {
                if (el.getAttribute('data-testid')) {
                    return `[data-testid="${el.getAttribute('data-testid')}"]`;
                }
                if (el.id) {
                    if (document.querySelectorAll(`#${CSS.escape(el.id)}`).length === 1) {
                        return `#${el.id}`;
                    }
                }
                
                const placeholder = el.getAttribute('placeholder');
                if (placeholder && document.querySelectorAll(`[placeholder="${CSS.escape(placeholder)}"]`).length === 1) {
                    return `[placeholder="${placeholder}"]`;
                }

                const name = el.getAttribute('name');
                if (name && document.querySelectorAll(`[name="${CSS.escape(name)}"]`).length === 1) {
                    return `[name="${name}"]`;
                }

                const text = el.innerText || el.textContent || "";
                const cleanText = text.trim().replace(/\\s+/g, ' ');
                if (cleanText && cleanText.length > 0 && cleanText.length < 50) {
                    const escapedText = cleanText.replace(/"/g, '\\\\\\"');
                    return `text="${escapedText}"`;
                }

                let path = [];
                let current = el;
                while (current && current.nodeType === Node.ELEMENT_NODE) {
                    let selector = current.nodeName.toLowerCase();
                    if (current.id) {
                        selector += `#${current.id}`;
                        path.unshift(selector);
                        break;
                    } else {
                        let sibCount = 0;
                        let sibIndex = 0;
                        let sib = current.parentNode ? current.parentNode.firstChild : null;
                        while (sib) {
                            if (sib.nodeType === Node.ELEMENT_NODE && sib.nodeName === current.nodeName) {
                                sibCount++;
                                if (sib === current) {
                                    sibIndex = sibCount;
                                }
                            }
                            sib = sib.nextSibling;
                        }
                        if (sibCount > 1) {
                            selector += `:nth-of-type(${sibIndex})`;
                        }
                    }
                    path.unshift(selector);
                    current = current.parentNode;
                }
                return path.join(' > ');
            }

            for (const el of candidates) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                if (
                    rect.width > 0 &&
                    rect.height > 0 &&
                    style.visibility !== 'hidden' &&
                    style.display !== 'none' &&
                    !el.disabled
                ) {
                    let text = (el.innerText || el.textContent || "").trim().replace(/\\s+/g, ' ');
                    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
                        text = el.value || el.getAttribute('placeholder') || el.getAttribute('aria-label') || "";
                    }
                    const type = el.tagName.toLowerCase();
                    const selector = getSelector(el);
                    elements.push({
                        type: type,
                        text: text,
                        selector: selector,
                        role: el.getAttribute('role') || type,
                        attributes: {
                          id: el.id || null,
                          name: el.getAttribute('name') || null,
                          placeholder: el.getAttribute('placeholder') || null,
                          'aria-label': el.getAttribute('aria-label') || null,
                          'data-testid': el.getAttribute('data-testid') || null,
                        }
                    });
                }
            }
            return elements;
        }
        """
        try:
            return await self.page.evaluate(js_script)
        except Exception as e:
            return [{"error": f"Failed to extract visible elements: {str(e)}"}]

    def get_network_log(self) -> List[Dict[str, Any]]:
        """Returns and clears the network log accumulated since last retrieval."""
        logs = list(self.network_logs)
        self.network_logs.clear()
        return logs

    # ==========================================
    # OBSERVATION METHODS
    # ==========================================

    async def screenshot(self) -> str:
        """Captures a screenshot of the current page and returns the absolute file path."""
        screenshot_dir = os.path.join(self.workspace_dir, "screenshots")
        os.makedirs(screenshot_dir, exist_ok=True)
        filename = f"screenshot_{int(time.time() * 1000)}.png"
        path = os.path.join(screenshot_dir, filename)
        await self.page.screenshot(path=path)
        return path

    def get_url(self) -> str:
        """Returns the current URL of the page."""
        return self.page.url

    def get_console_logs(self) -> List[Dict[str, Any]]:
        """Returns and clears the console logs accumulated since last retrieval."""
        logs = list(self.console_logs)
        self.console_logs.clear()
        return logs
