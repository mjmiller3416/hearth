// Music (Spotify), as the screens and the tools see it. Shared between the
// server (src/lib/spotify) and the client views: no tokens, no Spotify ids
// beyond a speaker's.

/** What a person can ask for by name. */
export type MusicKind = "track" | "album" | "artist" | "playlist";
export const MUSIC_KINDS: readonly MusicKind[] = ["track", "album", "artist", "playlist"];

/** The name each kind of Hearth screen takes among Spotify's speakers ("Play music on this screen"). */
export const SCREEN_SPEAKER_NAMES = { wall: "Hearth Wall", phone: "Hearth Phone", personal: "Hearth Screen" } as const;

/** True when a speaker is a Hearth screen: one that can be asked to register again. */
export function isScreenSpeaker(name: string): boolean {
  return (Object.values(SCREEN_SPEAKER_NAMES) as string[]).includes(name);
}

/** Something that can play music: a Spotify Connect device the account can see right now. */
export interface Speaker {
  id: string;
  name: string;
  /** Spotify's own word for it: "Speaker", "Smartphone", "Computer", "TV"… */
  type: string;
  /** True for the one music is on (or was last on). */
  active: boolean;
  /** 0 to 100, or null when the speaker doesn't let its volume be set from outside. */
  volume: number | null;
  /** True for the speaker music goes to when nobody names one (Settings → Music). */
  isDefault: boolean;
}

/** What is on right now. */
export interface NowPlaying {
  playing: boolean;
  /** Null when Spotify won't say (an ad, a private session). */
  item: {
    kind: "track" | "episode";
    name: string;
    /** The artists, or the show for an episode. */
    by: string;
    album: string | null;
    /** A cover picture's address (Spotify's image server), or null. */
    art: string | null;
    /** Its page on Spotify, for the link Spotify asks for beside its covers. */
    url: string | null;
  } | null;
  speaker: { id: string | null; name: string; volume: number | null } | null;
  shuffle: boolean;
}

/** GET /api/music */
export interface MusicPayload {
  /** The Spotify app's id and secret are set on the server. */
  configured: boolean;
  /** Someone has signed the household's Spotify account in. */
  connected: boolean;
  /** The account's display name, for Settings. */
  account: string | null;
  defaultSpeaker: { id: string; name: string } | null;
  /** When Spotify will ask for the sign-in again (ISO), or null when not connected. */
  signInEnds: string | null;
  /** Null when nothing is playing or paused anywhere. */
  now: NowPlaying | null;
  /** A sentence, when Spotify couldn't be asked just now. */
  error?: string;
}

/** GET /api/music/speakers */
export interface SpeakersPayload {
  speakers: Speaker[];
}
