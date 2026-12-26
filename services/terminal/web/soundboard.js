// The switches of SOUNDBOARD.toml: one for the whole tool, one for each sound. They edit the text
// of the file, thus the comments and the order of the file stay as they are.

const ENABLED = /^(\s*enabled\s*=\s*)(true|false)\b/;

/** [{ name, on, line, missing }]. `name` is null for the whole tool. `line` is the line of the
 *  `enabled` key, or the line before which `flip` adds it. No key means enabled. */
export function switches(text) {
  const found = [{ name: null, on: true, line: 0, missing: true }];
  text.split("\n").forEach((content, i) => {
    if (/^\s*\[\[\s*sound\s*\]\]/.test(content)) {
      found.push({ name: "", on: true, line: i + 1, missing: true });
      return;
    }
    const item = found[found.length - 1];
    const name = content.match(/^\s*name\s*=\s*["']([^"']*)["']/);
    if (name && item.name !== null) item.name = name[1];
    const enabled = content.match(ENABLED);
    if (enabled) Object.assign(item, { on: enabled[2] === "true", line: i, missing: false });
  });
  return found;
}

/** The text of the file with this switch turned. */
export function flip(text, item) {
  const lines = text.split("\n");
  if (item.missing) lines.splice(item.line, 0, `enabled = ${!item.on}`);
  else lines[item.line] = lines[item.line].replace(ENABLED, `$1${!item.on}`);
  return lines.join("\n");
}
