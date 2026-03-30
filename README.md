# VoleHub

Official skill registry for [OpenVole](https://github.com/openvole/openvole).

## Install a skill

```bash
vole skill install skill-web-summary
```

## Search skills

```bash
vole skill search web
```

## Publish a skill

1. Create a skill with `vole skill create my-skill`
2. Edit `.openvole/skills/my-skill/SKILL.md`
3. Run `vole skill publish ./path/to/skill` to prepare
4. Create a PR against this repo with your SKILL.md in `skills/<name>/`

## Skill format

```yaml
---
name: my-skill
description: "What this skill does"
requiredTools:
  - tool_name_1
  - tool_name_2
tags:
  - category
  - keyword
---

# Skill Title

Instructions for the agent...
```

## License

MIT
