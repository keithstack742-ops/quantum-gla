const crypto = require("node:crypto");

function u32(value) {
  const buffer = Buffer.alloc(4);
  buffer.writeUInt32LE(value);
  return buffer;
}

function u64(value) {
  const buffer = Buffer.alloc(8);
  buffer.writeBigUInt64LE(BigInt(value));
  return buffer;
}

function text(value) {
  const bytes = Buffer.from(value.normalize("NFC"), "utf8");
  return Buffer.concat([u32(bytes.length), bytes]);
}

function float64(value) {
  if (!Number.isFinite(value)) throw new Error("non-finite value");
  const buffer = Buffer.alloc(8);
  buffer.writeDoubleLE(Object.is(value, -0) ? 0 : value);
  return buffer;
}

function stateDigest(amplitude, phase) {
  const amplitudes = Buffer.concat(amplitude.map(float64));
  const phases = Buffer.concat(phase.map((value) => {
    let reduced = value % (2 * Math.PI);
    if (reduced < 0) reduced += 2 * Math.PI;
    if (reduced >= 2 * Math.PI || reduced === 0) reduced = 0;
    return float64(reduced);
  }));
  const bytes = Buffer.concat([
    Buffer.from("QF-CONTENT\0", "ascii"),
    text("qf.v0.2"),
    text("FieldStateV2"),
    text("amplitude_l2_unit"),
    text("binary64-le"),
    u32(amplitude.length),
    u64(amplitudes.length),
    amplitudes,
    u32(phase.length),
    u64(phases.length),
    phases,
  ]);
  return crypto.createHash("sha256").update(bytes).digest("hex");
}

process.stdout.write(stateDigest([1], [0]) + "\n");
process.stdout.write(
  stateDigest([0.6, 0.8], [Math.PI, -0.125]) + "\n"
);
