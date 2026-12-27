import assert from "node:assert/strict";
import test from "node:test";
import {
  canAcceptDragTypes,
  classifyClipboardPaste,
  classifyDropPayload,
  type ClipboardItemLike,
} from "../src/lib/chatDropPaste";

interface FakeFile {
  name: string;
  type: string;
}

interface FakeElement {
  kind: string;
  name: string;
}

function makeFile(name: string, type: string): FakeFile {
  return { name, type };
}

function makeClipboardItem(
  kind: string,
  type: string,
  file: FakeFile | null
): ClipboardItemLike<FakeFile> {
  return {
    kind,
    type,
    getAsFile: () => file,
  };
}

test("canAcceptDragTypes accepts dragMime or Files and rejects unrelated types", () => {
  const mime = "application/x-poe-element";
  assert.strictEqual(canAcceptDragTypes([mime], mime), true);
  assert.strictEqual(canAcceptDragTypes(["Files"], mime), true);
  assert.strictEqual(canAcceptDragTypes([mime, "Files"], mime), true);
  assert.strictEqual(canAcceptDragTypes(["text/plain"], mime), false);
  assert.strictEqual(canAcceptDragTypes([], mime), false);
});

test("classifyDropPayload parses dragPayload before inspecting dropped files", () => {
  const element: FakeElement = { kind: "gem", name: "Fireball" };
  const img = makeFile("shot.png", "image/png");

  assert.deepStrictEqual(
    classifyDropPayload<FakeElement, FakeFile>({
      dragPayload: JSON.stringify(element),
      files: [img],
    }),
    { kind: "element", element }
  );

  const malformed = classifyDropPayload<FakeElement, FakeFile>({
    dragPayload: "{bad json",
    files: [img],
  });
  assert.strictEqual(malformed.kind, "malformed_element");
  assert.ok(malformed.error instanceof SyntaxError);
});

test("classifyDropPayload classifies image drops and ignores non-image or empty drops", () => {
  const img1 = makeFile("a.png", "image/png");
  const txt = makeFile("b.txt", "text/plain");
  const img2 = makeFile("c.webp", "image/webp");

  assert.deepStrictEqual(
    classifyDropPayload<FakeElement, FakeFile>({
      dragPayload: "",
      files: [img1],
    }),
    { kind: "images", files: [img1] }
  );

  assert.deepStrictEqual(
    classifyDropPayload<FakeElement, FakeFile>({
      dragPayload: "",
      files: [img1, txt, img2],
    }),
    { kind: "images", files: [img1, img2] }
  );

  assert.deepStrictEqual(
    classifyDropPayload<FakeElement, FakeFile>({
      dragPayload: "",
      files: [txt],
    }),
    { kind: "ignore" }
  );

  assert.deepStrictEqual(
    classifyDropPayload<FakeElement, FakeFile>({
      dragPayload: "",
      files: [],
    }),
    { kind: "ignore" }
  );
});

test("classifyClipboardPaste keeps only non-null file image items using distinct instances", () => {
  const wrongKindFile = makeFile("wrong-kind.png", "image/png");
  const wrongMimeFile = makeFile("wrong-mime.txt", "text/plain");
  const validFile = makeFile("valid.png", "image/png");

  const items: ClipboardItemLike<FakeFile>[] = [
    makeClipboardItem("string", "image/png", wrongKindFile),
    makeClipboardItem("file", "text/plain", wrongMimeFile),
    makeClipboardItem("file", "image/png", null),
    makeClipboardItem("file", "image/png", validFile),
  ];

  const result = classifyClipboardPaste(items, "Item Class: Rings", () => true);
  assert.deepStrictEqual(result, { kind: "images", files: [validFile] });
  if (result.kind === "images") {
    assert.strictEqual(result.files[0], validFile);
  }
});

test("classifyClipboardPaste handles null, undefined, empty, PoE item text, and plain text", () => {
  const seen: string[] = [];
  const isPoe = (text: string): boolean => {
    seen.push(text);
    return text.startsWith("Item Class:");
  };

  assert.deepStrictEqual(classifyClipboardPaste(null, "hello", isPoe), {
    kind: "default",
  });
  assert.deepStrictEqual(classifyClipboardPaste(undefined, "hello", isPoe), {
    kind: "default",
  });
  assert.deepStrictEqual(classifyClipboardPaste([], "hello", isPoe), {
    kind: "default",
  });

  const itemText = "Item Class: Amulets\nRarity: Rare";
  assert.deepStrictEqual(classifyClipboardPaste([], itemText, isPoe), {
    kind: "poe_item_text",
    text: itemText,
  });

  const onlyRejected = [
    makeClipboardItem("string", "image/png", makeFile("wrong.png", "image/png")),
    makeClipboardItem("file", "text/plain", makeFile("note.txt", "text/plain")),
    makeClipboardItem("file", "image/png", null),
  ];
  assert.deepStrictEqual(classifyClipboardPaste(onlyRejected, itemText, isPoe), {
    kind: "poe_item_text",
    text: itemText,
  });
  assert.deepStrictEqual(seen, ["hello", "hello", "hello", itemText, itemText]);
});
