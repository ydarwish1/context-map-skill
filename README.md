# Map

**See what Claude loads before you type your first word, and what you can cut.**

Every session, Claude Code preloads your skill descriptions, your tool names, your `CLAUDE.md` and your memory. That fills Claude's head before you start. `/map` draws all of it on one page and tells you what to do about it.

![The top of the page: how many tokens load before you type](images/headline.png)
![The map: a block for each skill, MCP server and memory file, with its tokens and uses](images/map.png)

*Photos of the real page, made from an example setup. A bigger block means more tokens.*

## What it audits

1. **Your skills**
2. **Your MCP servers**, with their tool names
3. **Your memory files:** every `CLAUDE.md`, rules file and memory file that loads
4. **The token cost of each one**
5. **How often you use it**

Then you get a detailed audit of what you can get rid of:

- **CUT, FIX or KEEP** for every part, with the reason and what it saves
- **Do these first:** a short list, biggest win first
- **Old instructions:** lines that are doubled, that conflict, or that point to files that are gone, each with a shorter version

![The advice for each part: CUT, FIX or KEEP](images/advice.png)

It changes nothing until you pick the numbers. Say "do 1 and 3" and Claude does it. You can undo it.

## Install

The easy way: paste this into Claude Code.

```text
Clone https://github.com/ydarwish1/context-map-skill into the folder .claude/skills/map in my home folder.
```

By hand, on Mac or in PowerShell on Windows:

```bash
git clone https://github.com/ydarwish1/context-map-skill "$HOME/.claude/skills/map"
```

Then start a new Claude Code session and type:

```text
/map
```

The page opens in your browser. The list and the advice are in the chat.

To update later:

```bash
git -C "$HOME/.claude/skills/map" pull
```

## What's inside

| Path | What it is |
|---|---|
| `SKILL.md` | the skill |
| `scripts/map.py`, `scripts/audit.py` | measure your setup, make the advice, turn things off and on |
| `scripts/page.html` | the page with the map |

By Yusif Darwish ([@yusifdarw](https://instagram.com/yusifdarw)). MIT licence.
