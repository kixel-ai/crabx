// Run with `node --test site/page.test.mjs`: style.css pairs each tab group's inputs, tabs, and panels by position.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const page = read("index.html");
const all = (text, pattern) => [...text.matchAll(pattern)];

// Each group, from its opening tag to the end of its panels.
const groups = all(page, /<div class="[^"]*\btabbed\b[^"]*">([\s\S]*?<div class="run[^"]*">[\s\S]*?)\n {4}<\/div>\n {2}<\/div>/g).map(
	(match) => match[1],
);

test("each tab group pairs its own radios with its tabs and panels, in order", () => {
	assert.equal(groups.length, all(page, /\btabbed\b/g).length);
	const names = new Set();
	for (const group of groups) {
		const inputs = all(group, /<input type="radio" name="([^"]+)" id="([^"]+)"( checked)?>/g);
		const labels = all(group, /<label for="([^"]+)">/g).map((match) => match[1]);
		const panels = all(group, /<pre class="cmd">/g);
		// style.css lists four positions.
		assert.ok(inputs.length >= 2 && inputs.length <= 4, group);
		assert.deepEqual(labels, inputs.map((match) => match[2]));
		assert.equal(panels.length, inputs.length);
		assert.equal(inputs.filter((match) => match[3]).length, 1, "one tab is checked");
		assert.equal(new Set(inputs.map((match) => match[1])).size, 1, "a group shares one name");
		assert.ok(!names.has(inputs[0][1]), "each group has its own name");
		names.add(inputs[0][1]);
	}
});

test("the copied install command defaults to npx's self-install", () => {
	const install = groups[0];
	assert.match(install, /<input type="radio" name="install" id="install-npm" checked>/);
	assert.match(install, /<button class="copy"/);
	const first = install.match(/<pre class="cmd"><code>.*?<span class="sel">(.*?)<\/span><\/code><\/pre>/)[1];
	assert.equal(first.replace(/<[^>]+>/g, ""), "npx @kixel/crabx@latest install crabx");
});
