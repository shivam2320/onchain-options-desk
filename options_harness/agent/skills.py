"""Progressive disclosure: descriptions in context, bodies loaded on demand."""

from pathlib import Path


class Skills:
    def __init__(self, root=None):
        self.root = Path(root) if root else Path(__file__).parent / "skills"
        self.items = {}
        for path in sorted(self.root.glob("*/SKILL.md")):
            text = path.read_text()
            if not text.startswith("---\n") or "\n---\n" not in text[4:]:
                raise ValueError("Skill requires frontmatter: %s" % path)
            header, body = text[4:].split("\n---\n", 1)
            fields = {}
            for line in header.splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    fields[key.strip()] = value.strip().strip('"')
            name, description = fields.get("name"), fields.get("description")
            if name != path.parent.name or not description or name in self.items:
                raise ValueError("Invalid skill metadata: %s" % path)
            self.items[name] = {"name": name, "description": description, "body": body.strip()}

    def catalog(self):
        return [{"name": s["name"], "description": s["description"]} for s in self.items.values()]

    def load(self, name):
        if name not in self.items:
            raise ValueError("Unknown skill: " + name)
        return self.items[name]
