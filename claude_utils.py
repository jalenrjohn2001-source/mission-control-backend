"""
Shared Claude utilities for the Jchrono Inc. outreach pipeline.
Supports two modes:
  - "cli" (local): calls the claude CLI binary
  - "api" (hosted): calls the Anthropic API directly

Mode is set via CLAUDE_MODE env var (default: "cli").

Jeremiah 29:11
"""

import asyncio
import json
import os
import re
from typing import Optional


def _get_mode() -> str:
    return os.environ.get("CLAUDE_MODE", "cli")


def _get_api_key() -> str:
    return os.environ.get("ANTHROPIC_API_KEY", "")


async def call_claude(prompt: str, max_turns: int = 2, timeout: int = 120) -> Optional[dict]:
    """Call Claude and parse JSON response.

    Uses CLI mode locally, Anthropic API when hosted.
    Returns parsed JSON dict or None if failed.
    """
    mode = _get_mode()

    if mode == "api":
        return await _call_api(prompt, timeout)
    else:
        return await _call_cli(prompt, max_turns, timeout)


async def _call_cli(prompt: str, max_turns: int, timeout: int) -> Optional[dict]:
    """Call Claude via CLI binary (local mode)."""
    cmd = ["claude", "-p", prompt, "--output-format", "text", "--max-turns", str(max_turns)]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        output = stdout.decode(errors="replace")

        match = re.search(r"\{[\s\S]*\}", output)
        if match:
            return json.loads(match.group())
        return None
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return None
    except json.JSONDecodeError:
        return None
    except Exception:
        return None


async def _call_api(prompt: str, timeout: int) -> Optional[dict]:
    """Call Claude via Anthropic API (hosted mode)."""
    api_key = _get_api_key()
    if not api_key:
        return None

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)

        # Run in executor to avoid blocking the event loop
        loop = asyncio.get_event_loop()
        response = await asyncio.wait_for(
            loop.run_in_executor(None, lambda: client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
            )),
            timeout=timeout,
        )

        output = response.content[0].text

        match = re.search(r"\{[\s\S]*\}", output)
        if match:
            return json.loads(match.group())
        return None

    except asyncio.TimeoutError:
        return None
    except json.JSONDecodeError:
        return None
    except ImportError:
        # anthropic package not installed, fall back to CLI
        return await _call_cli(prompt, 2, timeout)
    except Exception:
        return None
