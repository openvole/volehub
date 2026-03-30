<p align="center">
  <img src="https://raw.githubusercontent.com/openvole/openvole/main/assets/vole.png" alt="VoleHub" width="150">
</p>

<h1 align="center">VoleHub</h1>

<p align="center">
  <strong>Official skill registry for <a href="https://github.com/openvole/openvole">OpenVole</a>.</strong>
</p>

---

## Install a skill

```bash
vole skill install web-summary
```

## Search skills

```bash
vole skill search web
vole skill search summary
```

## List installed VoleHub skills

```bash
vole skill hub
```

## Available Skills

| Skill | Description | Required Tools |
|-------|-------------|---------------|
| `web-summary` | Browse a website and provide a concise summary | `browser_navigate`, `browser_content` |

## Publish a skill

1. Create your skill locally:
   ```bash
   vole skill create my-skill
   ```
2. Edit `.openvole/skills/my-skill/SKILL.md` with your instructions
3. Prepare for publishing:
   ```bash
   vole skill publish .openvole/skills/my-skill
   ```
4. Fork this repo and add your `SKILL.md` in `skills/<name>/`
5. Create a PR — automated checks will validate format and scan for issues

## Skill format

```yaml
---
name: my-skill
description: "What this skill does"
version: 1.0.0
requiredTools:
  - tool_name_1
  - tool_name_2
tags:
  - category
  - keyword
---

# Skill Title

Instructions for the agent when this skill is activated...
```

### Fields

| Field | Required | Description |
|-------|----------|-------------|
| `name` | Yes | Unique skill name (lowercase, hyphens) |
| `description` | Yes | One-line description shown in search results |
| `version` | No | Semantic version (default: 1.0.0) |
| `requiredTools` | No | Tools this skill needs — skill only activates when all are available |
| `optionalTools` | No | Tools that enhance the skill but aren't required |
| `tags` | No | Keywords for search discovery |

### Activation

Skills activate automatically when their `requiredTools` are all registered in the tool registry. If `web-summary` requires `browser_navigate` and `browser_content`, it only activates when `paw-browser` is loaded.

## Security

- All skills are verified via SHA-256 hash on install
- Skills are markdown files — no executable code
- Skills can only use tools that are already registered and permitted
- Report suspicious skills by opening an issue

## ClawHub Compatibility

VoleHub skills use the same `SKILL.md` format as [ClawHub](https://clawhub.ai). Skills written for OpenClaw work on OpenVole and vice versa:

```bash
# Install from ClawHub
vole clawhub install summarize

# Install from VoleHub
vole skill install web-summary
```

## Contributing

We welcome community skills! See the publish instructions above. Keep skills focused, well-documented, and test them before submitting.

## License

MIT
