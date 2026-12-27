import assert from "node:assert/strict";
import test from "node:test";
import {
  appendImageWithinCap,
  planImageBatch,
  validateImageDataUrl,
} from "../src/lib/chatAttachments";

interface FakeFile {
  name: string;
  type: string;
}

function makeFile(name: string, type: string): FakeFile {
  return { name, type };
}

test("planImageBatch returns null when input is empty or has no image files", () => {
  assert.strictEqual(planImageBatch([], 0, 4), null);
  assert.strictEqual(
    planImageBatch(
      [makeFile("note.txt", "text/plain"), makeFile("doc.pdf", "application/pdf")],
      0,
      4
    ),
    null
  );
});

test("planImageBatch filters non-image files and accepts batches fitting available slots", () => {
  const img1 = makeFile("a.png", "image/png");
  const txt = makeFile("note.txt", "text/plain");
  const img2 = makeFile("b.webp", "image/webp");

  const exact = planImageBatch([img1, txt, img2], 2, 4);
  assert.deepStrictEqual(exact, {
    accepted: [img1, img2],
    notice: { kind: "none" },
  });

  const single = planImageBatch([img1], 3, 4);
  assert.deepStrictEqual(single, {
    accepted: [img1],
    notice: { kind: "none" },
  });
});

test("planImageBatch truncates when valid images exceed available slots", () => {
  const img1 = makeFile("a.png", "image/png");
  const img2 = makeFile("b.jpeg", "image/jpeg");
  const img3 = makeFile("c.gif", "image/gif");

  assert.deepStrictEqual(planImageBatch([img1, img2, img3], 2, 4), {
    accepted: [img1, img2],
    notice: { kind: "truncated", count: 2, max: 4 },
  });

  assert.deepStrictEqual(planImageBatch([img1, img2], 3, 4), {
    accepted: [img1],
    notice: { kind: "truncated", count: 1, max: 4 },
  });
});

test("planImageBatch reports max notice when existingCount equals or exceeds maxImages", () => {
  const img1 = makeFile("a.png", "image/png");

  assert.deepStrictEqual(planImageBatch([img1], 4, 4), {
    accepted: [],
    notice: { kind: "max", max: 4 },
  });

  assert.deepStrictEqual(planImageBatch([img1], 6, 4), {
    accepted: [],
    notice: { kind: "max", max: 4 },
  });
});

test("validateImageDataUrl rejects non-strings and non-image data URLs", () => {
  for (const invalid of [null, undefined, 42, {}, []]) {
    assert.deepStrictEqual(validateImageDataUrl(invalid, 100), {
      ok: false,
      reason: "invalid",
    });
  }
  assert.deepStrictEqual(validateImageDataUrl("", 100), {
    ok: false,
    reason: "invalid",
  });
  assert.deepStrictEqual(validateImageDataUrl("data:text/plain;base64,YQ==", 100), {
    ok: false,
    reason: "invalid",
  });
  assert.deepStrictEqual(validateImageDataUrl("https://example.com/a.png", 100), {
    ok: false,
    reason: "invalid",
  });
});

test("validateImageDataUrl enforces maxChars boundary inclusively", () => {
  const sample = "data:image/png;base64,AAAA";
  assert.deepStrictEqual(validateImageDataUrl(sample, sample.length), {
    ok: true,
    dataUrl: sample,
  });
  assert.deepStrictEqual(validateImageDataUrl(sample, sample.length + 1), {
    ok: true,
    dataUrl: sample,
  });
  assert.deepStrictEqual(validateImageDataUrl(sample, sample.length - 1), {
    ok: false,
    reason: "too_large",
  });
});

test("appendImageWithinCap appends below cap and returns same reference at or above cap", () => {
  const underCap = ["data:image/png;base64,1", "data:image/png;base64,2"];
  const added = "data:image/png;base64,3";
  const next = appendImageWithinCap(underCap, added, 3);
  assert.deepStrictEqual(next, [...underCap, added]);
  assert.notStrictEqual(next, underCap);
  assert.strictEqual(underCap.length, 2);

  assert.strictEqual(appendImageWithinCap(next, "data:image/png;base64,4", 3), next);
  assert.strictEqual(appendImageWithinCap(next, "data:image/png;base64,4", 2), next);
});
