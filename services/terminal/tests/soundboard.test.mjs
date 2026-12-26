// The switches of SOUNDBOARD.toml. Run: node --test tests/soundboard.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { flip, switches } from "../web/soundboard.js";

const TEXT = `# enabled = false in a comment is not a key
enabled = true

[[sound]]
name = "skype"
enabled = false  # kept

[[sound]]
name = "bruh"
`;
const state = (text) => switches(text).map((s) => [s.name, s.on]);

test("reads the tool and each sound; no key means enabled", () => {
  assert.deepEqual(state(TEXT), [[null, true], ["skype", false], ["bruh", true]]);
});

test("a turn changes one switch only, and a second turn gives it back", () => {
  switches(TEXT).forEach((item, i) => {
    const turned = flip(TEXT, item);
    const expected = state(TEXT);
    expected[i][1] = !expected[i][1];
    assert.deepEqual(state(turned), expected);
    assert.deepEqual(state(flip(turned, switches(turned)[i])), state(TEXT));
  });
  assert.match(flip(TEXT, switches(TEXT)[1]), /enabled = true  # kept/);
});

test("a file with no global key gets one before the first table", () => {
  const bare = '[[sound]]\nname = "a"\n';
  assert.equal(flip(bare, switches(bare)[0]), `enabled = false\n${bare}`);
});

test("the real file has the skype sound", () => {
  const real = readFileSync(new URL("../../io_voix/config/SOUNDBOARD.toml", import.meta.url), "utf8");
  assert.ok(switches(real).some((s) => s.name === "skype"));
});
