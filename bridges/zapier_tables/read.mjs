#!/usr/bin/env node
/**
 * Zapier Tables -> JSON bridge for invoice_tracking.
 *
 * Usage:   node read.mjs --table <TABLE_ID>
 * Creds:   INVOICE_TRACKING_ZAPIER_CLIENT_ID and INVOICE_TRACKING_ZAPIER_CLIENT_SECRET,
 *          read from the repo's .env file (two folders up). A variable already set in
 *          the environment wins over .env. Never pass secrets as arguments.
 * Output:  a JSON array of records on stdout: [{"id": "...", "data": {...}}, ...]
 *          `data` is keyed by the Table's field names (keyMode "names").
 *          Soft-deleted (trashed) records are left out.
 * Errors:  a message on stderr and a non-zero exit code. Never prints record contents
 *          to stderr (the records contain personal data).
 *
 * Called by src/invoice_tracking/connectors/tutorbird/zapier_tables.py.
 * Zapier Tables has no REST API. The Zapier SDK (TypeScript/JS only) exposes
 * listTableRecords, which is why this bridge exists (docs/adr/0002).
 * API checked against the pinned @zapier/zapier-sdk 0.118.0 README.
 */

import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createZapierSdk } from "@zapier/zapier-sdk";

const ENV_FILE = fileURLToPath(new URL("../../.env", import.meta.url));

function parseArgs(argv) {
  const i = argv.indexOf("--table");
  return { table: i >= 0 ? argv[i + 1] : undefined };
}

const { table } = parseArgs(process.argv.slice(2));
if (!table) {
  process.stderr.write("usage: node read.mjs --table <TABLE_ID>\n");
  process.exit(2);
}
// loadEnvFile (Node >= 20.12) never overrides variables already in the environment.
if (existsSync(ENV_FILE)) process.loadEnvFile(ENV_FILE);
const clientId = process.env.INVOICE_TRACKING_ZAPIER_CLIENT_ID;
const clientSecret = process.env.INVOICE_TRACKING_ZAPIER_CLIENT_SECRET;
if (!clientId || !clientSecret) {
  process.stderr.write(
    "INVOICE_TRACKING_ZAPIER_CLIENT_ID and INVOICE_TRACKING_ZAPIER_CLIENT_SECRET " +
      `must be set in ${ENV_FILE}\n`,
  );
  process.exit(2);
}

try {
  const zapier = createZapierSdk({ credentials: { clientId, clientSecret } });
  const records = [];
  const pages = zapier.listTableRecords({
    table,
    keyMode: "names",
    trash: "exclude",
    pageSize: 1000,
  });
  for await (const record of pages.items()) {
    records.push({ id: record.id, data: record.data });
  }
  process.stdout.write(JSON.stringify(records));
} catch (err) {
  // Only the error's type and message: never the request or response bodies.
  const name = err?.name ?? "Error";
  const message = String(err?.message ?? err).slice(0, 500);
  process.stderr.write(`read.mjs: ${name}: ${message}\n`);
  process.exit(1);
}
