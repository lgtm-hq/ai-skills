/** Private, one-request stdin protocol for the engine. No CLI flags or network. */
import { readFileSync } from "node:fs";
import { verifyAttestation } from "./attestation.ts";

process.stdout.write(verifyAttestation(JSON.parse(readFileSync(0, "utf8"))));
