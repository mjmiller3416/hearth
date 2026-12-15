import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import {
  addPhoto,
  forgetPhoto,
  idForBytes,
  isPhotoId,
  listPhotos,
  looksLikeJpeg,
  MAX_BYTES,
  MAX_PHOTOS,
  removePhoto,
} from "./store";
import type { PhotosPayload } from "./types";

// The rules for the family photos, shared by the wall's routes and the
// importer's. SERVER-ONLY. The caller has already authenticated.

/** GET /api/photos */
export async function photoList(): Promise<ActionResult> {
  const { photos, durable } = await listPhotos();
  return ok({ photos, durable, max: MAX_PHOTOS } satisfies PhotosPayload);
}

/** A valid ISO date-time, or null. */
function parseTaken(value: string | null): string | null {
  if (!value) return null;
  const t = Date.parse(value);
  return Number.isNaN(t) ? null : new Date(t).toISOString();
}

const TOO_LARGE = "That photo is too large. Resize it first.";

/**
 * A request's body as a photo, reading no further than a photo may be long:
 * the size limit used to be checked only after the whole body was in memory,
 * whatever its size. Returns the refusal instead when it is too large.
 */
export async function photoBytes(req: Request): Promise<Uint8Array | ActionResult> {
  if (Number(req.headers.get("content-length") ?? "0") > MAX_BYTES) return fail(TOO_LARGE, 413);
  const reader = req.body?.getReader();
  if (!reader) return new Uint8Array();
  const pieces: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BYTES) {
      await reader.cancel().catch(() => {});
      return fail(TOO_LARGE, 413);
    }
    pieces.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const piece of pieces) {
    bytes.set(piece, at);
    at += piece.byteLength;
  }
  return bytes;
}

/**
 * Keep one uploaded JPEG. `id` is given by the importer (stable per source
 * file) and worked out from the bytes for a phone upload. `byPerson` is a
 * person adding it on purpose, which also brings back one that was removed.
 */
export async function keepPhoto(
  bytes: Uint8Array,
  options: { id?: string; takenAt: string | null; byPerson: boolean },
): Promise<ActionResult> {
  if (bytes.length === 0) return fail("Send the photo as the request body.");
  if (bytes.length > MAX_BYTES) return fail(TOO_LARGE, 413);
  if (!looksLikeJpeg(bytes)) return fail("Photos must be JPEG.", 415);
  const id = options.id ?? idForBytes(bytes);
  if (!isPhotoId(id)) return fail("Bad photo id.");

  const result = await addPhoto(id, bytes, parseTaken(options.takenAt), options.byPerson);
  if (result === "full") return fail(`Hearth keeps at most ${MAX_PHOTOS} photos. Remove some first.`, 409);
  return ok({ id, status: result }, result === "added" ? 201 : 200);
}

/** DELETE /api/photos/<id> */
export async function dropPhoto(id: string): Promise<ActionResult> {
  if (!isPhotoId(id)) return fail("Bad photo id.");
  return (await removePhoto(id)) ? noContent() : fail("That photo isn't here anymore.", 404);
}

/** GET /api/photos/import : what the importer needs to skip. */
export async function importState(): Promise<ActionResult> {
  const { photos, removed } = await listPhotos();
  return ok({
    have: photos.map((p) => p.id),
    // When each was taken, so the Photos app can match today's wall to its library.
    taken: Object.fromEntries(photos.map((p) => [p.id, p.takenAt])),
    removed,
    max: MAX_PHOTOS,
  });
}

/** DELETE /api/photos/import/<id> : the Photos app took it off its wall album. */
export async function forgetImported(id: string): Promise<ActionResult> {
  if (!isPhotoId(id)) return fail("Bad photo id.");
  await forgetPhoto(id);
  return noContent();
}
