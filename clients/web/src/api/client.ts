/**
 * API client for Ferelix backend
 * Uses openapi-fetch for type-safe API calls with automatic token refresh
 */

import createClient, { type Middleware } from "openapi-fetch";
import {
    account,
    accounts,
    forget,
    type Grant,
    installation,
    locked,
    MAX_ACCOUNTS,
    moveAccount,
    selected,
    storeGrant,
} from "@/services/accounts";
import { SESSION_EXPIRED_EVENT } from "@/services/authNavigation";
import type { components, paths } from "./types";

const TOKEN_KEY = "auth_access_token";
const REFRESH_KEY = "auth_refresh_token";
let tokenGeneration = 0;

// Re-export types from generated OpenAPI types
export type DashboardLibrary = components["schemas"]["DashboardLibrary"];
export type Library = components["schemas"]["LibrarySchema"];
export type LibraryCreate = components["schemas"]["LibraryCreate"];
export type LibraryUpdate = components["schemas"]["LibraryUpdate"];
export type MediaFile = components["schemas"]["MediaFileSchema"];
export type MediaCardInfo = components["schemas"]["MediaCardSchema"];
export type ItemCard = components["schemas"]["ItemCardSchema"];
export type ItemDetail = components["schemas"]["ItemDetailSchema"];
export type MetadataItem = components["schemas"]["MetadataItemSchema"];
export type MetadataPatch = components["schemas"]["MetadataPatch"];
export type MetadataJob = components["schemas"]["MetadataJobSchema"];
export type User = components["schemas"]["UserSchema"];
export type UserCreate = components["schemas"]["UserCreate"];
export type UserUpdate = components["schemas"]["UserUpdate"];
export type MediaView = components["schemas"]["MediaViewSchema"];
export type MediaViewUpdate = components["schemas"]["MediaViewUpdate"];
export type Job = components["schemas"]["JobSchema"];
export type JobExecution = components["schemas"]["JobExecutionSchema"];
export type ActiveStream = components["schemas"]["ActiveStreamSchema"];
export type RecommendationRow = components["schemas"]["RecommendationRowSchema"];
export type RecommendationRowCreate = components["schemas"]["RecommendationRowCreate"];
export type RecommendationRowUpdate = components["schemas"]["RecommendationRowUpdate"];
export type Settings = components["schemas"]["SettingsSchema"];
export type SettingsUpdate = components["schemas"]["SettingsUpdate"];
export type GpuSnapshot = components["schemas"]["GpuSnapshot"];
export type GpuPolicy = components["schemas"]["GpuPolicy"];
export type GpuRule = components["schemas"]["GpuRule"];
export type HardwareAccelerationStatus = components["schemas"]["HardwareAccelerationStatus"];
export type DirectoryItem = components["schemas"]["DirectoryItem"];
export type HomepageRow = components["schemas"]["HomepageRow"];
export type DeviceProfile = components["schemas"]["DeviceProfile"];
export type PlaybackInfoResponse = components["schemas"]["PlaybackInfoResponse"];
export type PlaybackSession = components["schemas"]["PlaybackSessionSchema"];
export type PlaybackSessionHeartbeatResponse = components["schemas"]["PlaybackSessionHeartbeatResponse"];
export type StreamInfo = components["schemas"]["StreamInfo"];
export type TranscodingJob = components["schemas"]["TranscodingJobSchema"];
export type LogLine = components["schemas"]["WindowLine"];
export type LogsResponse = components["schemas"]["LogWindow"];
export type LogsConfig = components["schemas"]["LogsConfigResponse"];

export interface MediaAccess {
    sessionId: string;
    token: string;
}

/** Media URLs use a revocable playback grant, independent of short-lived API tokens. */
export function mediaSessionUrl(value: string, access?: MediaAccess): string {
    if (!access?.sessionId || !access.token) throw new Error("No active playback session");
    const url = new URL(value, window.location.origin);
    if (url.origin !== window.location.origin) throw new Error("Invalid media origin");
    url.searchParams.delete("api_key");
    url.searchParams.set("session_id", access.sessionId);
    url.searchParams.set("media_token", access.token);
    return `${url.pathname}${url.search}${url.hash}`;
}

/**
 * Get access token from localStorage
 */
export function getAccessToken(): string | null {
    return account()?.access_token ?? localStorage.getItem(TOKEN_KEY);
}

/**
 * Get refresh token from localStorage
 */
export function getRefreshToken(): string | null {
    return account()?.refresh_token ?? localStorage.getItem(REFRESH_KEY);
}

/**
 * Save tokens to localStorage
 */
function persistTokens(accessToken: string, refreshToken: string): void {
    localStorage.setItem(TOKEN_KEY, accessToken);
    localStorage.setItem(REFRESH_KEY, refreshToken);
}
export function saveTokens(accessToken: string, refreshToken: string): void {
    tokenGeneration++;
    persistTokens(accessToken, refreshToken);
}

/**
 * Clear tokens from localStorage
 */
export function clearTokens(): void {
    tokenGeneration++;
    const id = selected();
    if (id) forget(id);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
}

/**
 * Check if user is authenticated
 */
export function isAuthenticated(): boolean {
    return !!getAccessToken();
}

function expireSession(): void {
    const wasAuthenticated = isAuthenticated();
    clearTokens();
    if (wasAuthenticated) window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}

const refreshes = new Map<string, Promise<string>>();
const replayRequests = new WeakMap<Request, Request>();
const requestGenerations = new WeakMap<Request, string>();
function sessionKey() {
    return `${tokenGeneration}:${account()?.session_id ?? "legacy"}`;
}

function apiErrorMessage(error: unknown, fallback: string): string {
    if (error && typeof error === "object" && "detail" in error) {
        const detail = (error as { detail?: unknown }).detail;
        if (typeof detail === "string" && detail) {
            return detail;
        }
    }
    return fallback;
}

/**
 * Attempt to refresh the access token
 */
export async function restoreLegacyAccount() {
    if (!localStorage.getItem(REFRESH_KEY)) return;
    await locked("legacy", async () => {
        if (!localStorage.getItem(REFRESH_KEY)) return;
        try {
            await rotate();
        } catch {
            /* Leave existing credentials intact on transient failure. */
        }
    });
}

async function refreshAccessToken(): Promise<string> {
    const id = selected();
    const original = getRefreshToken();
    if (!id) return rotate();
    return locked(id, async () => {
        if (id !== selected() || !account(id)) throw new Error("Session changed");
        if (original !== getRefreshToken()) return account(id)?.access_token ?? "";
        return rotate();
    });
}

async function rotate(): Promise<string> {
    const generation = tokenGeneration;
    const refreshToken = getRefreshToken();

    if (!refreshToken) {
        throw new Error("No refresh token available");
    }

    const response = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        signal: AbortSignal.timeout(12000),
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ refresh_token: refreshToken }),
    });

    if (generation !== tokenGeneration || refreshToken !== getRefreshToken())
        throw new Error("Session changed during refresh");
    if (!response.ok) {
        if (response.status === 401 || response.status === 403) expireSession();
        throw new Error("Token refresh failed");
    }

    const data = await response.json();
    if (generation !== tokenGeneration) throw new Error("Session changed during refresh");
    if (refreshToken !== getRefreshToken()) throw new Error("Session changed");
    if (data.user) {
        storeGrant(data, !selected());
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(REFRESH_KEY);
    } else persistTokens(data.access_token, data.refresh_token);
    return data.access_token;
}

/**
 * Auth middleware for openapi-fetch
 * Adds Authorization header and handles token refresh on 401
 */
const authMiddleware: Middleware = {
    async onRequest({ request }) {
        requestGenerations.set(request, sessionKey());
        const accessToken = getAccessToken();
        if (accessToken) {
            request.headers.set("Authorization", `Bearer ${accessToken}`);
        }
        // Clone before fetch consumes a JSON/FormData request body.
        replayRequests.set(request, request.clone());
        return request;
    },

    async onResponse({ request, response }) {
        const generation = requestGenerations.get(request);
        if (generation !== sessionKey()) throw new Error("Session changed during request");
        if (response.status === 401 && getRefreshToken()) {
            let refreshPromise = refreshes.get(generation);
            if (!refreshPromise) {
                refreshPromise = refreshAccessToken().finally(() => refreshes.delete(generation));
                refreshes.set(generation, refreshPromise);
            }
            // All waiting requests share both the success and failure of this refresh.
            const accessToken = await refreshPromise;
            if (generation !== sessionKey()) throw new Error("Session changed during request");
            const retry = replayRequests.get(request);
            if (!retry) throw new Error("Request cannot be retried");
            retry.headers.set("Authorization", `Bearer ${accessToken}`);
            const retriedResponse = await fetch(retry);
            if (generation !== sessionKey()) throw new Error("Session changed during request");
            if (retriedResponse.status === 401) expireSession();
            return retriedResponse;
        }
        if (response.status === 401) expireSession();
        return response;
    },
};

// Create the type-safe API client
const client = createClient<paths>({ baseUrl: "" });
client.use(authMiddleware);

// Also create a public client (no auth middleware) for login/setup endpoints
const publicClient = createClient<paths>({ baseUrl: "" });

// Export the raw client for direct access if needed
export { client, publicClient };

// Export authentication-related functions
export async function acceptAccount(data: Grant) {
    await locked("add", async () => {
        const id = String(data.user.id);
        const old = account(id);
        // Another tab may have filled the last slot during QR approval.
        if (!old && accounts().length >= MAX_ACCOUNTS) {
            await publicClient.POST("/api/v1/auth/logout", {
                headers: { Authorization: `Bearer ${data.access_token}` },
                body: { refresh_token: data.refresh_token },
            });
            location.replace("/accounts");
            throw new Error("Account limit reached");
        }
        const replacing = old && old.session_id !== data.session_id;
        const index = replacing ? accounts().findIndex((entry) => entry.session_id === old.session_id) : -1;
        if (replacing) await removeAccount(id);
        tokenGeneration++;
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(REFRESH_KEY);
        storeGrant(data, true, old?.position);
        if (index >= 0) moveAccount(data.session_id, index);
    });
}

export async function checkAccount(id: string, remove = false) {
    return locked(id, async () => {
        let saved = account(id);
        if (!saved) return;
        const headers = () => ({ Authorization: "Bearer " + saved?.access_token });
        const request = () =>
            remove
                ? publicClient.POST("/api/v1/auth/logout", {
                      signal: AbortSignal.timeout(12000),
                      headers: headers(),
                      body: { refresh_token: saved?.refresh_token ?? "" },
                  })
                : publicClient.GET("/api/v1/users/me/identity", {
                      signal: AbortSignal.timeout(12000),
                      headers: headers(),
                  });
        let result = await request();
        if (result.response.status === 401) {
            const refreshed = await publicClient.POST("/api/v1/auth/refresh", {
                signal: AbortSignal.timeout(12000),
                body: { refresh_token: saved.refresh_token },
            });
            if (account(id)?.refresh_token !== saved.refresh_token) return;
            if (refreshed.response.status === 401) {
                forget(id);
                return;
            }
            if (!refreshed.data) throw new Error("Refresh unavailable");
            saved = refreshed.data;
            storeGrant(saved, false);
            result = await request();
        }
        if (!result.response.ok) throw new Error("Account unavailable");
        if (account(id)?.session_id !== saved.session_id) return;
        if (remove) forget(id);
        else if (
            result.data &&
            "username" in result.data &&
            (saved.user.username !== result.data.username ||
                saved.user.profile_image_url !== result.data.profile_image_url)
        ) {
            storeGrant({ ...saved, user: { ...saved.user, ...result.data } }, false);
        }
    });
}
export const removeAccount = (id: string) => checkAccount(id, true);
export const unraid = {
    async status() {
        const { data } = await client.GET("/api/v1/unraid");
        if (!data) throw new Error("Cannot read Unraid settings");
        return data;
    },
    async start(nas: string) {
        const { data } = await client.POST("/api/v1/unraid/start", { body: { nas } });
        if (!data) throw new Error("Cannot start authorization");
        return data;
    },
    async finish(ticket: components["schemas"]["Ticket"]) {
        const { response } = await client.POST("/api/v1/unraid/finish", { body: ticket });
        return response.status;
    },
    async disconnect() {
        const { response } = await client.DELETE("/api/v1/unraid");
        if (!response.ok) throw new Error("Cannot disconnect Unraid");
    },
};

export const recovery = {
    async request(username: string) {
        const { response } = await publicClient.POST("/api/v1/auth/forgot-password", { body: { username } });
        if (!response.ok) throw new Error("Request failed");
    },
    async inbox() {
        const { data } = await client.GET("/api/v1/dashboard/recovery");
        if (!data) throw new Error("Cannot load requests");
        return data;
    },
    async resolve(key: string, password?: string) {
        const params = { path: { key } };
        const { response } = password
            ? await client.POST("/api/v1/dashboard/recovery/{key}", { params, body: { password } })
            : await client.DELETE("/api/v1/dashboard/recovery/{key}", { params });
        if (!response.ok) throw new Error("Cannot resolve request");
    },
};

export const auth = {
    /**
     * Login
     */
    async login(
        username: string,
        password: string,
        deviceInfo?: string | null,
        newPassword?: string,
    ): Promise<{ access_token: string; refresh_token: string; user?: User }> {
        const { data, error, response } = await publicClient.POST("/api/v1/auth/login", {
            signal: AbortSignal.timeout(15000),
            body: {
                username,
                password,
                new_password: newPassword,
                ...installation(),
                device_info: deviceInfo?.slice(0, 64) || installation().device_info,
            },
        });

        if (error || !data) {
            throw Object.assign(new Error("Login failed"), { status: response.status });
        }

        await acceptAccount(data);
        return data as { access_token: string; refresh_token: string; user?: User };
    },

    /**
     * Logout
     */
    async logout(): Promise<void> {
        const id = selected();
        if (id) {
            await removeAccount(id);
            tokenGeneration++;
            return;
        }
        const refreshToken = getRefreshToken();
        const accessToken = getAccessToken();
        clearTokens();

        if (refreshToken) {
            try {
                await publicClient.POST("/api/v1/auth/logout", {
                    signal: AbortSignal.timeout(5000),
                    headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
                    body: { refresh_token: refreshToken },
                });
            } catch (error) {
                console.error("Logout request failed:", error);
            }
        }
    },

    /**
     * Check setup status
     */
    async checkSetupStatus(): Promise<{ setup_complete: boolean } | null> {
        const { data } = await publicClient.GET("/api/v1/setup/status");
        return (data as { setup_complete: boolean }) ?? null;
    },

    /**
     * Create admin account (first-time setup)
     */
    async createAdmin(
        username: string,
        password: string,
        language = "en",
    ): Promise<{ access_token: string; refresh_token: string } | null> {
        const { data, error } = await publicClient.POST("/api/v1/setup/admin", {
            body: { username, password, language, ...installation() },
        });

        if (error || !data) throw new Error(apiErrorMessage(error, "Setup failed"));
        if (data.access_token && data.refresh_token) {
            await acceptAccount(data);
        }

        return data ?? null;
    },

    /**
     * Get current user information
     */
    async getCurrentUser(): Promise<User> {
        const current = account();
        if (current?.scope === "viewer") {
            const { data } = await client.GET("/api/v1/users/me/identity");
            if (!data) throw new Error("Identity unavailable");
            return { ...current.user, ...data };
        }
        const { data, error } = await client.GET("/api/v1/users/me", { signal: AbortSignal.timeout(15000) });
        if (error || !data) {
            throw new Error("Failed to get current user");
        }
        return data;
    },

    /**
     * Update current user information
     */
    async updateCurrentUser(userData: UserUpdate): Promise<User> {
        const { data, error } = await client.PATCH("/api/v1/users/me", {
            body: userData,
        });
        if (error || !data) {
            throw new Error(apiErrorMessage(error, "Failed to update current user"));
        }
        return data;
    },

    /**
     * Upload current user's cropped profile image
     */
    async uploadCurrentUserProfileImage(image: File): Promise<User> {
        const formData = new FormData();
        formData.append("image", image);
        const accessToken = getAccessToken();
        const response = await fetch("/api/v1/users/me/profile-image", {
            method: "PUT",
            headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
            body: formData,
        });
        if (!response.ok) {
            throw new Error("Failed to upload profile image");
        }
        return (await response.json()) as User;
    },

    /**
     * Delete current user's profile image
     */
    async deleteCurrentUserProfileImage(): Promise<User> {
        const accessToken = getAccessToken();
        const response = await fetch("/api/v1/users/me/profile-image", {
            method: "DELETE",
            headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
        });
        if (!response.ok) {
            throw new Error("Failed to delete profile image");
        }
        return (await response.json()) as User;
    },
};

export type FollowedCard = components["schemas"]["FollowedCard"];
export type FollowTarget = Pick<FollowedCard, "kind" | "tmdb_id">;

export type WatchlistSort = NonNullable<
    NonNullable<paths["/api/v1/users/me/watchlist-page"]["get"]["parameters"]["query"]>["sort"]
>;
export type SavedCard = components["schemas"]["SavedCard"];

export const watchlist = {
    async page(skip: number, limit: number, sort: WatchlistSort, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/users/me/watchlist-page", {
            params: { query: { skip, limit, sort } },
            signal,
        });
        if (error || !data) throw new Error("Failed to load Watchlist");
        return data;
    },
    async followed(skip = 0, limit = 48, signal?: AbortSignal, options: { availableOnly?: boolean } = {}) {
        const { data, error } = await client.GET("/api/v1/users/me/followed", {
            params: { query: { skip, limit, available_only: options.availableOnly } },
            signal,
        });
        if (error || !data) throw new Error("Failed to load followed titles");
        return data;
    },
    async follow(path: FollowTarget, language: string, save: boolean) {
        const result = save
            ? await client.PUT("/api/v1/users/me/followed/{kind}/{tmdb_id}", { params: { path, query: { language } } })
            : await client.DELETE("/api/v1/users/me/followed/{kind}/{tmdb_id}", { params: { path } });
        if (result.error || result.data !== save) throw new Error("Failed to update followed title");
        return result.data;
    },
    async acknowledge({ kind, tmdb_id }: FollowTarget) {
        const { error } = await client.PUT("/api/v1/users/me/followed/{kind}/{tmdb_id}/seen", {
            params: { path: { kind, tmdb_id } },
        });
        if (error) throw new Error("Failed to acknowledge arrival");
    },
    async list(skip = 0, limit = 49, signal?: AbortSignal): Promise<MediaCardInfo[]> {
        const { data, error } = await client.GET("/api/v1/users/me/watchlist", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000),
            params: { query: { skip, limit } },
        });
        if (error || !data) throw new Error("Failed to get watchlist");
        return data;
    },
    async add(mediaId: number) {
        const { data, error } = await client.PUT("/api/v1/users/me/watchlist/{media_id}", {
            signal: AbortSignal.timeout(15000),
            params: { path: { media_id: mediaId } },
        });
        if (error || !data) throw new Error("Failed to add to watchlist");
        return data;
    },
    async remove(mediaId: number) {
        const { data, error } = await client.DELETE("/api/v1/users/me/watchlist/{media_id}", {
            signal: AbortSignal.timeout(15000),
            params: { path: { media_id: mediaId } },
        });
        if (error || !data) throw new Error("Failed to remove from watchlist");
        return data;
    },
};

export type LibrarySort = NonNullable<NonNullable<paths["/api/v1/items"]["get"]["parameters"]["query"]>["sort"]>;

export type CatalogueGroup = components["schemas"]["CatalogueGroup"];
export type CatalogueRule = components["schemas"]["CatalogueRule"];
export type CatalogueFilters = { advanced?: CatalogueGroup } & Pick<
    paths["/api/v1/items/alphabet"]["get"]["parameters"]["query"],
    | "available_titles"
    | "row_id"
    | "genres"
    | "year_from"
    | "year_to"
    | "watched"
    | "min_score"
    | "preset"
    | "technology"
    | "actor"
    | "director"
>;

type FilterQuery = paths["/api/v1/items/filter-values"]["get"]["parameters"]["query"];
export type CatalogueFacet = FilterQuery["field"];

export const items = {
    async seasonEpisode(season_id: number, number: number, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/items/{season_id}/episodes/{number}", {
            params: { path: { season_id, number } },
            signal,
        });
        if (error || !data) throw new Error("Episode unavailable");
        return data;
    },
    async filterValues(query: FilterQuery, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/items/filter-values", {
            params: { query },
            signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
        });
        if (error || !data) throw new Error("Failed to load filter values");
        return data;
    },
    async genres(library_id: number, kind: "movie" | "series", signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/items/genres", {
            params: { query: { library_id, kind } },
            signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
        });
        if (error || !data) throw new Error("Failed to load genres");
        return data;
    },
    async alphabet(
        library_id: number,
        kind: "movie" | "series" | "collection",
        signal: AbortSignal,
        filters: CatalogueFilters = {},
    ) {
        const { data, error } = await client.GET("/api/v1/items/alphabet", {
            params: { query: { library_id, kind, ...filters, advanced: JSON.stringify(filters.advanced) } },
            signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
        });
        if (error || !data) throw new Error("Failed to load catalogue index");
        return data;
    },
    async watchSelection(ids: number[], watched: boolean, token?: string) {
        const { data, error, response } = await client.POST("/api/v1/items/selection/watch-state", {
            body: { item_ids: ids, watched, preview: token === undefined, revision_token: token },
            signal: AbortSignal.timeout(30000),
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update viewing history")), {
                status: response.status,
            });
        return data;
    },
    async list(
        options: CatalogueFilters & {
            library_id?: number;
            kind?: ItemCard["kind"];
            parent_id?: number;
            collection_id?: number;
            available_titles?: boolean;
            sort?: LibrarySort;
            seed?: number;
            q?: string;
            skip?: number;
            limit?: number;
        },
        signal?: AbortSignal,
    ): Promise<ItemCard[]> {
        const { data, error } = await client.GET("/api/v1/items", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { query: { limit: 49, ...options, advanced: JSON.stringify(options.advanced) } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load items"));
        return data;
    },
    async get(itemId: number, signal?: AbortSignal): Promise<ItemDetail> {
        const { data, error } = await client.GET("/api/v1/items/{item_id}", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load item"));
        return data;
    },
    async forFile(mediaId: number, signal?: AbortSignal): Promise<ItemDetail | null> {
        const { data, error } = await client.GET("/api/v1/items/for-file/{media_id}", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { path: { media_id: mediaId } },
        });
        if (error) throw new Error(apiErrorMessage(error, "Failed to resolve item"));
        return data ?? null;
    },
    async resume(limit = 24, signal?: AbortSignal): Promise<ItemCard[]> {
        const { data, error } = await client.GET("/api/v1/items/resume", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { query: { limit } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load resume items"));
        return data;
    },
    async nextUp(limit = 24, signal?: AbortSignal): Promise<ItemCard[]> {
        const { data, error } = await client.GET("/api/v1/items/next-up", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { query: { limit } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load next episodes"));
        return data;
    },
    async continuation(itemId: number, mode: "next" | "continue", signal?: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/items/{item_id}/continuation", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { path: { item_id: itemId }, query: { mode } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load continuation"));
        return data;
    },
    async setWatched(itemId: number, watched: boolean, expectedRevision: number) {
        const { data, error, response } = await client.PUT("/api/v1/items/{item_id}/watch-state", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { watched, expected_revision: expectedRevision },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update watched state")), {
                status: response.status,
            });
        return data;
    },
    async bulkWatched(itemId: number, watched: boolean, revisionToken?: string) {
        const { data, error, response } = await client.POST("/api/v1/items/{item_id}/watch-state/bulk", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { watched, preview: revisionToken === undefined, revision_token: revisionToken },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update watched state")), {
                status: response.status,
            });
        return data;
    },
    artworkUrl(value: string | null | undefined): string | null {
        if (!value) return null;
        const url = new URL(value, window.location.origin);
        if (url.origin === "https://image.tmdb.org" && url.pathname.startsWith("/t/p/")) return url.href;
        if (url.origin !== window.location.origin) return null;
        const token = getAccessToken();
        if (token) url.searchParams.set("api_key", token);
        return `${url.pathname}${url.search}`;
    },
};

export type ArtworkOption = components["schemas"]["ArtworkOption"];
export type ArtworkDraft = Partial<Record<ArtworkOption["role"], File | string>>;
export type SuggestionField = paths["/api/v1/dashboard/metadata/suggestions"]["get"]["parameters"]["query"]["field"];

export type SeasonMapping = components["schemas"]["SeasonMapping"];
export type ManagerName = "sonarr" | "radarr";
export type ManagerConfig = components["schemas"]["Credentials"];

export const metadata = {
    async managers() {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/managers");
        if (error || !data) throw new Error("Cannot load managers");
        return data;
    },
    async configure(manager: ManagerName, body: ManagerConfig) {
        const { data, error } = await client.PUT("/api/v1/dashboard/metadata/managers/{manager}", {
            params: { path: { manager } },
            body,
        });
        if (error || !data) throw new Error("Cannot configure manager");
        return data;
    },
    async removeManager(manager: ManagerName) {
        const { response } = await client.DELETE("/api/v1/dashboard/metadata/managers/{manager}", {
            params: { path: { manager } },
        });
        if (!response.ok) throw new Error("Cannot remove manager");
    },
    async mapSeasons(itemId: number, expectedRevision: number, mappings: SeasonMapping[]) {
        const { data, error, response } = await client.PUT(
            "/api/v1/dashboard/metadata/items/{item_id}/season-mappings",
            {
                params: { path: { item_id: itemId } },
                body: { expected_revision: expectedRevision, mappings },
            },
        );
        if (error || !data) throw Object.assign(new Error("Cannot map seasons"), { status: response.status });
        return data;
    },
    async refreshSelection(ids: number[]) {
        const { data, error } = await client.POST("/api/v1/dashboard/metadata/selection/refresh", {
            body: { item_ids: ids },
            signal: AbortSignal.timeout(30000),
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to refresh selection"));
        return data;
    },
    async collectionSuggestions(q: string, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/collection-suggestions", {
            params: { query: { q } },
            signal,
        });
        if (error || !data) throw new Error("Suggestions unavailable");
        return data;
    },
    async suggestions(field: SuggestionField, q: string, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/suggestions", {
            params: { query: { field, q } },
            signal,
        });
        if (error || !data) throw new Error("Suggestions unavailable");
        return data;
    },
    async artworkOptions(itemId: number, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/items/{item_id}/artwork-options", {
            params: { path: { item_id: itemId } },
            signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
        });
        if (error || !data) throw new Error("Artwork unavailable");
        return data;
    },
    async updateWithFiles(itemId: number, patch: MetadataPatch, files: FormData) {
        const payload = JSON.stringify(patch);
        files.set("payload", payload);
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/edit", {
            params: { path: { item_id: itemId } },
            signal: AbortSignal.timeout(60000),
            body: { payload },
            bodySerializer: () => files,
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update metadata")), {
                status: response.status,
            });
        return data;
    },
    async get(itemId: number, signal?: AbortSignal): Promise<MetadataItem> {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/items/{item_id}", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load metadata"));
        return data;
    },
    async update(itemId: number, body: MetadataPatch): Promise<MetadataItem> {
        const { data, error, response } = await client.PATCH("/api/v1/dashboard/metadata/items/{item_id}", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body,
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update metadata")), {
                status: response.status,
            });
        return data;
    },
    async search(
        q: string,
        kind: "movie" | "series" | "collection",
        locale: string,
        provider: "tmdb",
        signal?: AbortSignal,
        year?: number,
    ) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/search", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
            params: { query: { q, kind, locale, provider, year } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to search metadata"));
        return data;
    },
    async providers(signal?: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/providers", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30000)]) : AbortSignal.timeout(30000),
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load providers"));
        return data;
    },
    async preview(
        kind: "movie" | "series" | "collection",
        provider: "tmdb" | "imdb",
        providerId: string,
        locale: string,
        signal: AbortSignal,
    ) {
        const { data, error } = await client.GET("/api/v1/dashboard/metadata/preview", {
            signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
            params: { query: { kind, provider, provider_id: providerId, locale } },
        });
        if (error || !data) throw new Error(apiErrorMessage(error, "Failed to load preview"));
        return data;
    },
    async detach(itemId: number, expectedRevision: number) {
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/detach", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { expected_revision: expectedRevision },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to detach item")), {
                status: response.status,
            });
        return data;
    },
    async identify(itemId: number, expectedRevision: number, provider: "tmdb", providerId: string) {
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/identify", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { expected_revision: expectedRevision, provider, provider_id: providerId },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to identify item")), {
                status: response.status,
            });
        return data;
    },
    async refresh(itemId: number, expectedRevision: number, mode: "missing" | "unlocked") {
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/refresh", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { expected_revision: expectedRevision, mode },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to refresh metadata")), {
                status: response.status,
            });
        return data;
    },
    async restore(itemId: number, expectedRevision: number, fields: string[]) {
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/restore", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: { expected_revision: expectedRevision, fields },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to restore metadata")), {
                status: response.status,
            });
        return data;
    },
    async associateEpisode(
        itemId: number,
        expectedRevision: number,
        targetItemId: number,
        targetRevision: number,
        targetEpisodeNumber?: number,
    ) {
        const { data, error, response } = await client.POST("/api/v1/dashboard/metadata/items/{item_id}/associate", {
            signal: AbortSignal.timeout(30000),
            params: { path: { item_id: itemId } },
            body: {
                expected_revision: expectedRevision,
                target_item_id: targetItemId,
                target_episode_number: targetEpisodeNumber,
                target_expected_revision: targetRevision,
            },
        });
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to associate episode")), {
                status: response.status,
            });
        return data;
    },
    async uploadImage(itemId: number, role: "poster" | "backdrop", file: File, expectedRevision: number) {
        const form = new FormData();
        form.append("file", file);
        form.append("expected_revision", String(expectedRevision));
        const { data, error, response } = await client.POST(
            "/api/v1/dashboard/metadata/items/{item_id}/images/{role}",
            {
                signal: AbortSignal.timeout(30000),
                params: { path: { item_id: itemId, role } },
                body: { file: "", expected_revision: expectedRevision },
                bodySerializer: () => form,
            },
        );
        if (error || !data)
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to update image")), {
                status: response.status,
            });
        return data;
    },
};

// Export media-related functions
export const media = {
    async search(q: string, skip = 0, limit = 49, signal?: AbortSignal): Promise<MediaCardInfo[]> {
        const { data, error } = await client.GET("/api/v1/media-files/search", {
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000),
            params: { query: { q, skip, limit, sort: "relevance" } },
        });
        if (error || !data) throw new Error("Failed to search media");
        return data;
    },
    /**
     * Get media files the current user started but has not finished
     */
    async getContinueWatching(limit = 24): Promise<MediaCardInfo[]> {
        const { data, error } = await client.GET("/api/v1/media-files/continue-watching", {
            params: { query: { limit } },
        });
        if (error || !data) {
            throw new Error("Failed to get continue watching media");
        }
        return data;
    },

    /**
     * Get media file by ID
     */
    async getMediaFile(id: number, signal?: AbortSignal): Promise<MediaFile> {
        const { data, error } = await client.GET("/api/v1/media/{media_id}", {
            signal,
            params: { path: { media_id: id } },
        });
        if (error || !data) {
            throw new Error("Failed to get media file");
        }
        return data;
    },

    /**
     * Get playback info for a media file
     * Returns recommended playback method (DirectPlay, DirectStream, Transcode)
     */
    async getPlaybackInfo(
        mediaId: number,
        deviceProfile: components["schemas"]["DeviceProfile"],
        options?: {
            allowVideoStreamCopy?: boolean;
            enableDirectPlay?: boolean;
            enableDirectStream?: boolean;
            enableTranscoding?: boolean;
            requestedResolution?: { width: number; height: number } | null;
            audioStreamIndex?: number;
            subtitleStreamIndex?: number;
            videoStreamIndex?: number;
            playbackSessionId?: string;
            playbackGeneration?: number;
            signal?: AbortSignal;
        },
    ): Promise<components["schemas"]["PlaybackInfoResponse"]> {
        const { data, error } = await client.POST("/api/v1/playback-info/{media_id}", {
            signal: options?.signal,
            params: { path: { media_id: mediaId } },
            body: {
                DeviceProfile: deviceProfile,
                EnableDirectPlay: options?.enableDirectPlay ?? true,
                EnableDirectStream: options?.enableDirectStream ?? true,
                EnableTranscoding: options?.enableTranscoding ?? true,
                AllowVideoStreamCopy: options?.allowVideoStreamCopy ?? true,
                AllowAudioStreamCopy: true,
                IsPlayback: true,
                RequestedResolution: options?.requestedResolution,
                AudioStreamIndex: options?.audioStreamIndex,
                SubtitleStreamIndex: options?.subtitleStreamIndex,
                VideoStreamIndex: options?.videoStreamIndex,
                PlaybackSessionId: options?.playbackSessionId,
                PlaybackGeneration: options?.playbackGeneration ?? 1,
            },
        });
        if (error || !data) {
            throw new Error("Failed to get playback info");
        }
        return data;
    },

    /**
     * Start HLS remux (container conversion only, fast)
     */
    async startRemux(
        mediaId: number,
        options: {
            audioStreamIndex?: number;
            startTime?: number;
            sessionId: string;
            playbackGeneration: number;
            videoStreamIndex?: number;
            signal?: AbortSignal;
        },
    ): Promise<components["schemas"]["TranscodingJobSchema"]> {
        const { data, error, response } = await client.POST("/api/v1/hls/{media_id}/remux", {
            signal: options.signal,
            params: {
                path: { media_id: mediaId },
                query: {
                    audio_stream_index: options?.audioStreamIndex,
                    start_time: options?.startTime,
                    session_id: options.sessionId,
                    playback_generation: options.playbackGeneration,
                    video_stream_index: options.videoStreamIndex,
                },
            },
        });
        if (error || !data) {
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to start remux")), {
                status: response.status,
            });
        }
        return data;
    },

    /**
     * Start HLS transcoding
     */
    async startTranscode(
        mediaId: number,
        options: {
            videoCodec?: string;
            audioCodec?: string;
            videoBitrate?: number;
            audioBitrate?: number;
            maxWidth?: number;
            maxHeight?: number;
            maxFrameRate?: number;
            audioStreamIndex?: number;
            subtitleStreamIndex?: number;
            startTime?: number;
            sessionId: string;
            playbackGeneration: number;
            videoStreamIndex?: number;
            signal?: AbortSignal;
        },
    ): Promise<components["schemas"]["TranscodingJobSchema"]> {
        const { data, error, response } = await client.POST("/api/v1/hls/{media_id}/start", {
            signal: options.signal,
            params: {
                path: { media_id: mediaId },
                query: {
                    video_codec: options?.videoCodec ?? "h264",
                    audio_codec: options?.audioCodec ?? "aac",
                    video_bitrate: options?.videoBitrate,
                    audio_bitrate: options?.audioBitrate,
                    max_width: options?.maxWidth,
                    max_height: options?.maxHeight,
                    max_frame_rate: options?.maxFrameRate,
                    audio_stream_index: options?.audioStreamIndex,
                    subtitle_stream_index: options?.subtitleStreamIndex,
                    start_time: options?.startTime,
                    session_id: options.sessionId,
                    playback_generation: options.playbackGeneration,
                    video_stream_index: options.videoStreamIndex,
                },
            },
        });
        if (error || !data) {
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to start transcode")), {
                status: response.status,
            });
        }
        return data;
    },

    /**
     * Start HLS audio-only transcode (video copy)
     */
    async startAudioTranscode(
        mediaId: number,
        options: {
            audioCodec?: string;
            audioBitrate?: number;
            audioStreamIndex?: number;
            startTime?: number;
            sessionId: string;
            playbackGeneration: number;
            videoStreamIndex?: number;
            signal?: AbortSignal;
        },
    ): Promise<components["schemas"]["TranscodingJobSchema"]> {
        const { data, error, response } = await client.POST("/api/v1/hls/{media_id}/audio-transcode", {
            signal: options.signal,
            params: {
                path: { media_id: mediaId },
                query: {
                    audio_codec: options?.audioCodec ?? "aac",
                    audio_bitrate: options?.audioBitrate ?? 128000,
                    audio_stream_index: options?.audioStreamIndex,
                    start_time: options?.startTime,
                    session_id: options.sessionId,
                    playback_generation: options.playbackGeneration,
                    video_stream_index: options.videoStreamIndex,
                },
            },
        });
        if (error || !data) {
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to start audio transcode")), {
                status: response.status,
            });
        }
        return data;
    },

    /**
     * Get HLS job status
     */
    async getHlsStatus(jobId: string, signal?: AbortSignal): Promise<components["schemas"]["TranscodingJobSchema"]> {
        const { data, error } = await client.GET("/api/v1/hls/{job_id}/status", {
            signal,
            params: { path: { job_id: jobId } },
        });
        if (error || !data) {
            throw new Error("Failed to get HLS status");
        }
        return data;
    },

    /**
     * Stop HLS transcoding job
     */
    async stopHls(jobId: string): Promise<void> {
        const { error } = await client.DELETE("/api/v1/hls/{job_id}/stop", {
            signal: AbortSignal.timeout(10000),
            params: { path: { job_id: jobId } },
        });
        if (error) {
            throw new Error("Failed to stop HLS job");
        }
    },

    /**
     * Get subtitle URL for external WebVTT
     */
    getSubtitleUrl(mediaId: number, streamIndex: number, access?: MediaAccess): string {
        return mediaSessionUrl(`/api/v1/subtitle/${mediaId}/${streamIndex}`, access);
    },

    getDirectStreamUrl(mediaId: number, access?: MediaAccess): string {
        return mediaSessionUrl(`/api/v1/stream/${mediaId}`, access);
    },

    /**
     * Get generated thumbnail URL
     */
    getThumbnailUrl(mediaId: number): string {
        const token = getAccessToken();
        const baseUrl = `/api/v1/media/${mediaId}/thumbnail`;
        return token ? `${baseUrl}?api_key=${token}` : baseUrl;
    },

    /**
     * Get HLS playlist URL
     */
    getHlsPlaylistUrl(jobId: string, access?: MediaAccess): string {
        return mediaSessionUrl(`/api/v1/hls/${jobId}/playlist.m3u8`, access);
    },
};

// Export library-related functions
export const libraries = {
    /**
     * Get all enabled libraries (for authenticated users)
     */
    async getLibraries(): Promise<Library[]> {
        const { data, error } = await client.GET("/api/v1/libraries");
        if (error || !data) {
            throw new Error("Failed to get libraries");
        }
        return data;
    },

    /**
     * Get items from a specific library
     */
    async getLibraryItems(libraryId: number, skip = 0, limit = 48, signal?: AbortSignal): Promise<MediaCardInfo[]> {
        const { data, error } = await client.GET("/api/v1/libraries/{library_id}/items", {
            signal,
            params: {
                path: { library_id: libraryId },
                query: { skip, limit },
            },
        });
        if (error || !data) {
            throw new Error("Failed to get library items");
        }
        return data;
    },

    async reorder(ids: number[]): Promise<void> {
        const { response } = await client.PUT("/api/v1/dashboard/library-order", { body: ids });
        if (!response.ok) throw new Error("Failed to save library order");
    },

    /**
     * Get all libraries (admin only - for management)
     */
    async getAllLibraries(): Promise<DashboardLibrary[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/libraries");
        if (error || !data) {
            throw new Error("Failed to get all libraries");
        }
        return data;
    },

    /**
     * Create a new library
     */
    async createLibrary(body: LibraryCreate): Promise<Library> {
        const { data, error, response } = await client.POST("/api/v1/dashboard/libraries", { body });
        if (error || !data) {
            throw Object.assign(new Error("Failed to create library"), { status: response.status });
        }
        return data;
    },

    /**
     * Update a library
     */
    async updateLibrary(id: number, libraryData: LibraryUpdate): Promise<Library> {
        const { data, error, response } = await client.PATCH("/api/v1/dashboard/libraries/{library_id}", {
            params: { path: { library_id: id } },
            body: libraryData,
        });
        if (error || !data) {
            throw Object.assign(new Error("Failed to update library"), { status: response.status });
        }
        return data;
    },

    /**
     * Delete a library
     */
    async deleteLibrary(id: number): Promise<void> {
        const { error } = await client.DELETE("/api/v1/dashboard/libraries/{library_id}", {
            params: { path: { library_id: id } },
        });
        if (error) {
            throw new Error("Failed to delete library");
        }
    },

    async refreshMetadata(libraryId: number): Promise<number> {
        const { data, error } = await client.POST("/api/v1/dashboard/metadata/libraries/{library_id}/refresh", {
            params: { path: { library_id: libraryId } },
        });
        if (error) throw new Error("Failed to refresh library metadata");
        return data;
    },

    /**
     * Trigger a scan for a specific library (admin only)
     */
    async scanLibrary(libraryId: number): Promise<void> {
        const { error } = await client.POST("/api/v1/dashboard/libraries/{library_id}/scan", {
            params: { path: { library_id: libraryId } },
        });
        if (error) {
            throw new Error("Failed to scan library");
        }
    },

    /**
     * Browse directories at a given path (admin only)
     */
    async browseDirectory(path: string): Promise<DirectoryItem[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/browse", {
            params: { query: { path } },
        });
        if (error || !data) {
            throw new Error("Failed to browse directory");
        }
        return data;
    },

    /**
     * Get homepage rows
     */
    async getHomepageRows(signal?: AbortSignal, seed?: number): Promise<HomepageRow[]> {
        const { data, error } = await client.GET("/api/v1/homepage/rows", { signal, params: { query: { seed } } });
        if (error || !data) {
            throw new Error("Failed to get homepage rows");
        }
        return data;
    },

    /**
     * Get rows for a specific library
     */
    async getLibraryRows(libraryId: number, signal?: AbortSignal, seed?: number): Promise<HomepageRow[]> {
        const { data, error } = await client.GET("/api/v1/libraries/{library_id}/rows", {
            signal,
            params: { path: { library_id: libraryId }, query: { seed } },
        });
        if (error || !data) {
            throw new Error("Failed to get library rows");
        }
        return data;
    },
};

// Export job-related functions
export const jobs = {
    /**
     * Get all scheduled jobs (admin only)
     */
    async getJobs(signal?: AbortSignal): Promise<Job[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/jobs", { signal });
        if (error || !data) {
            throw new Error("Failed to get jobs");
        }
        return data;
    },

    /**
     * Get job execution history (admin only)
     */
    async getJobHistory(before: number | undefined, limit: number, signal?: AbortSignal): Promise<JobExecution[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/jobs/history", {
            params: { query: { before, limit } },
            signal,
        });
        if (error || !data) {
            throw new Error("Failed to get job history");
        }
        return data;
    },

    /**
     * Trigger a job manually (admin only)
     */
    async triggerJob(jobId: string): Promise<void> {
        const { error } = await client.POST("/api/v1/dashboard/jobs/{job_id}/trigger", {
            params: { path: { job_id: jobId } },
        });
        if (error) {
            throw new Error("Failed to trigger job");
        }
    },

    /**
     * Cancel a running job (admin only)
     */
    async cancelJob(jobId: string): Promise<void> {
        const { error } = await client.POST("/api/v1/dashboard/jobs/{job_id}/cancel", {
            params: { path: { job_id: jobId } },
        });
        if (error) {
            throw new Error("Failed to cancel job");
        }
    },
};

// Export active stream-related functions
export const streams = {
    /**
     * Get active playback/transcoding streams across all users (admin only)
     */
    async getActiveStreams(): Promise<ActiveStream[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/streams");
        if (error || !data) {
            throw new Error("Failed to get active streams");
        }
        return data;
    },

    /**
     * Stop an active HLS/remux/transcoding stream
     */
    async stopStream(jobId: string): Promise<void> {
        const { error } = await client.DELETE("/api/v1/dashboard/streams/{session_id}", {
            params: { path: { session_id: jobId } },
        });
        if (error) {
            throw new Error("Failed to stop stream");
        }
    },
};

export const serverLogs = {
    async getConfig(): Promise<LogsConfig> {
        const { data, error } = await client.GET("/api/v1/dashboard/logs/config");
        if (error || !data) {
            throw new Error("Failed to get server logs configuration");
        }
        return data;
    },

    async getLogs(body: components["schemas"]["LogWindowQuery"], signal?: AbortSignal): Promise<LogsResponse> {
        const { data, error } = await client.POST("/api/v1/dashboard/logs/window", { body, signal });
        if (error || !data) throw new Error("Failed to get server logs");
        return data;
    },
};

// Export admin user-management functions
export const dashboardUsers = {
    async listUsers(): Promise<User[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/users");
        if (error || !data) {
            throw new Error("Failed to get users");
        }
        return data;
    },

    async createUser(userData: UserCreate): Promise<User> {
        const { data, error } = await client.POST("/api/v1/dashboard/users", {
            body: userData,
        });
        if (error || !data) {
            throw new Error("Failed to create user");
        }
        return data;
    },

    async updateUser(id: number, userData: UserUpdate): Promise<User> {
        const { data, error } = await client.PATCH("/api/v1/dashboard/users/{user_id}", {
            params: { path: { user_id: id } },
            body: userData,
        });
        if (error || !data) {
            throw new Error("Failed to update user");
        }
        return data;
    },

    async deleteUser(id: number): Promise<void> {
        const { error } = await client.DELETE("/api/v1/dashboard/users/{user_id}", {
            params: { path: { user_id: id } },
        });
        if (error) {
            throw new Error("Failed to delete user");
        }
    },

    async uploadProfileImage(id: number, image: File): Promise<User> {
        const formData = new FormData();
        formData.append("image", image);
        const accessToken = getAccessToken();
        const response = await fetch(`/api/v1/dashboard/users/${id}/profile-image`, {
            method: "PUT",
            headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
            body: formData,
        });
        if (!response.ok) {
            throw new Error("Failed to upload profile image");
        }
        return (await response.json()) as User;
    },

    async deleteProfileImage(id: number): Promise<User> {
        const { data, error } = await client.DELETE("/api/v1/dashboard/users/{user_id}/profile-image", {
            params: { path: { user_id: id } },
        });
        if (error || !data) {
            throw new Error("Failed to delete profile image");
        }
        return data;
    },
};

// Export playback session-related functions
export const playbackSessions = {
    async create(
        payload: {
            mediaFileId: number;
            itemId?: number;
            continuationFromItemId?: number;
            durationSeconds?: number | null;
            audioStreamIndex?: number | null;
            videoStreamIndex?: number | null;
            subtitleStreamIndex?: number | null;
        },
        signal?: AbortSignal,
    ): Promise<PlaybackSession> {
        const { data, error, response } = await client.POST("/api/v1/playback-sessions", {
            signal,
            body: {
                media_file_id: payload.mediaFileId,
                item_id: payload.itemId,
                continuation_from_item_id: payload.continuationFromItemId,
                duration_seconds: payload.durationSeconds,
                audio_stream_index: payload.audioStreamIndex,
                video_stream_index: payload.videoStreamIndex,
                subtitle_stream_index: payload.subtitleStreamIndex,
            },
        });
        if (error || !data) {
            throw Object.assign(new Error(apiErrorMessage(error, "Failed to create playback session")), {
                status: response.status,
            });
        }
        return data;
    },

    async heartbeat(
        sessionId: string,
        payload: {
            positionSeconds: number;
            playbackGeneration: number;
            durationSeconds?: number | null;
            isPaused: boolean;
            isBuffering?: boolean;
            playMethod?: string | null;
            transcodingType?: string | null;
            transcodingJobId?: string | null;
            audioStreamIndex?: number | null;
            videoStreamIndex?: number | null;
            subtitleStreamIndex?: number | null;
        },
    ): Promise<PlaybackSessionHeartbeatResponse> {
        const { data, error } = await client.POST("/api/v1/playback-sessions/{session_id}/heartbeat", {
            signal: AbortSignal.timeout(10000),
            params: { path: { session_id: sessionId } },
            body: {
                position_seconds: payload.positionSeconds,
                playback_generation: payload.playbackGeneration,
                duration_seconds: payload.durationSeconds,
                is_paused: payload.isPaused,
                is_buffering: payload.isBuffering ?? false,
                play_method: payload.playMethod,
                transcoding_type: payload.transcodingType,
                transcoding_job_id: payload.transcodingJobId,
                audio_stream_index: payload.audioStreamIndex,
                video_stream_index: payload.videoStreamIndex,
                subtitle_stream_index: payload.subtitleStreamIndex,
            },
        });
        if (error || !data) {
            throw new Error("Failed to update playback session");
        }
        return data;
    },

    /** Dispatch immediately during pagehide; keepalive survives document teardown. */
    async endKeepalive(sessionId: string): Promise<void> {
        const accessToken = getAccessToken();
        const response = await fetch(`/api/v1/playback-sessions/${encodeURIComponent(sessionId)}`, {
            method: "DELETE",
            keepalive: true,
            credentials: "same-origin",
            headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
        });
        if (!response.ok && response.status !== 404) throw new Error("Failed to end playback session");
    },

    async end(sessionId: string, signal?: AbortSignal): Promise<void> {
        const { error } = await client.DELETE("/api/v1/playback-sessions/{session_id}", {
            signal,
            params: { path: { session_id: sessionId } },
        });
        if (error) {
            throw new Error("Failed to end playback session");
        }
    },
};

// Export settings-related functions
export const settings = {
    async getImageUsage() {
        const { data, error } = await client.GET("/api/v1/dashboard/image-storage");
        if (error || !data) throw new Error("Cannot load image storage");
        return data;
    },
    /**
     * Get application settings (admin only)
     */
    async getSettings(): Promise<Settings> {
        const { data, error } = await client.GET("/api/v1/dashboard/settings");
        if (error || !data) {
            throw new Error("Failed to get settings");
        }
        return data;
    },

    /**
     * Update application settings (admin only)
     */
    async updateSettings(settingsData: SettingsUpdate): Promise<Settings> {
        const { data, error } = await client.PATCH("/api/v1/dashboard/settings", {
            body: settingsData,
        });
        if (error || !data) {
            throw new Error("Failed to update settings");
        }
        return data;
    },

    /**
     * Get detected hardware transcoding devices (admin only)
     */
    async getGpuActivity(): Promise<GpuSnapshot> {
        const { data, error } = await client.GET("/api/v1/dashboard/hardware-transcoding/live");
        if (error || !data) throw new Error("Failed to load GPU activity");
        return data;
    },
    async getHardwareTranscodingStatus(refresh = false): Promise<HardwareAccelerationStatus> {
        const { data, error } = await client.GET("/api/v1/dashboard/hardware-transcoding", {
            params: { query: { refresh } },
        });
        if (error || !data) {
            throw new Error("Failed to get hardware transcoding status");
        }
        return data;
    },
};

// Export recommendation row-related functions
export const recommendationRows = {
    async reorder(libraryId: number, ids: number[]) {
        const { error } = await client.PUT("/api/v1/dashboard/libraries/{library_id}/row-order", {
            params: { path: { library_id: libraryId } },
            body: ids,
        });
        if (error) throw error;
    },
    async preview(libraryId: number, criteria: components["schemas"]["CatalogueRow-Input"], signal: AbortSignal) {
        const { data, error, response } = await client.POST("/api/v1/dashboard/libraries/{library_id}/row-preview", {
            params: { path: { library_id: libraryId } },
            body: criteria,
            signal,
        });
        if (error || !data) throw Object.assign(new Error("Preview unavailable"), { status: response.status });
        return data;
    },
    /**
     * Get all recommendation rows (admin only)
     */
    async getRows(skip = 0, limit = 100): Promise<RecommendationRow[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/recommendation-rows", {
            params: { query: { skip, limit } },
        });
        if (error || !data) {
            throw new Error("Failed to get recommendation rows");
        }
        return data;
    },

    /**
     * Get recommendation row by ID (admin only)
     */
    async getRow(id: number): Promise<RecommendationRow> {
        const { data, error } = await client.GET("/api/v1/dashboard/recommendation-rows/{row_id}", {
            params: { path: { row_id: id } },
        });
        if (error || !data) {
            throw new Error("Failed to get recommendation row");
        }
        return data;
    },

    /**
     * Create a new recommendation row (admin only)
     */
    async createRow(rowData: RecommendationRowCreate): Promise<RecommendationRow> {
        const { data, error } = await client.POST("/api/v1/dashboard/recommendation-rows", {
            body: rowData,
        });
        if (error || !data) {
            throw new Error("Failed to create recommendation row");
        }
        return data;
    },

    /**
     * Update a recommendation row (admin only)
     */
    async updateRow(id: number, rowData: RecommendationRowUpdate): Promise<RecommendationRow> {
        const { data, error } = await client.PATCH("/api/v1/dashboard/recommendation-rows/{row_id}", {
            params: { path: { row_id: id } },
            body: rowData,
        });
        if (error || !data) {
            throw new Error("Failed to update recommendation row");
        }
        return data;
    },

    /**
     * Delete a recommendation row (admin only)
     */
    async deleteRow(id: number): Promise<void> {
        const { error } = await client.DELETE("/api/v1/dashboard/recommendation-rows/{row_id}", {
            params: { path: { row_id: id } },
        });
        if (error) {
            throw new Error("Failed to delete recommendation row");
        }
    },

    /**
     * Get recommendation rows for a library (admin only)
     */
    async getLibraryRows(libraryId: number): Promise<RecommendationRow[]> {
        const { data, error } = await client.GET("/api/v1/dashboard/libraries/{library_id}/recommendation-rows", {
            params: { path: { library_id: libraryId } },
        });
        if (error || !data) {
            throw new Error("Failed to get library recommendation rows");
        }
        return data;
    },

    /**
     * Add a recommendation row to a library (admin only)
     */
    async addLibraryRow(libraryId: number, rowData: RecommendationRowCreate): Promise<RecommendationRow> {
        const { data, error } = await client.POST("/api/v1/dashboard/libraries/{library_id}/recommendation-rows", {
            params: { path: { library_id: libraryId } },
            body: rowData,
        });
        if (error || !data) {
            throw new Error("Failed to add library recommendation row");
        }
        return data;
    },

    /**
     * Update a recommendation row's visibility for a library (admin only)
     */
    async updateLibraryRow(
        libraryId: number,
        rowId: number,
        rowData: RecommendationRowUpdate,
    ): Promise<RecommendationRow> {
        const { data, error } = await client.PATCH(
            "/api/v1/dashboard/libraries/{library_id}/recommendation-rows/{row_id}",
            {
                params: { path: { library_id: libraryId, row_id: rowId } },
                body: rowData,
            },
        );
        if (error || !data) {
            throw new Error("Failed to update library recommendation row");
        }
        return data;
    },

    /**
     * Remove a recommendation row from a library (admin only)
     */
    async removeLibraryRow(libraryId: number, rowId: number): Promise<void> {
        const { error } = await client.DELETE("/api/v1/dashboard/libraries/{library_id}/recommendation-rows/{row_id}", {
            params: { path: { library_id: libraryId, row_id: rowId } },
        });
        if (error) {
            throw new Error("Failed to remove library recommendation row");
        }
    },
};

export type ServerActivity = components["schemas"]["ActivitySnapshot"];

export const activity = {
    connect() {
        const url = new URL("/api/v1/activity/live", window.location.href);
        url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
        const socket = new WebSocket(url);
        socket.onopen = () => {
            const token = getAccessToken();
            if (token) socket.send(token);
            else socket.close();
        };
        return socket;
    },
    async snapshot(signal: AbortSignal): Promise<ServerActivity> {
        const { data, error } = await client.GET("/api/v1/activity", { signal });
        if (error || !data) throw new Error("Cannot read server activity");
        return data;
    },
};

export type ReaderActivity = components["schemas"]["ReaderActivity"];
export type TasteKind = "all" | "movie" | "series";
export type TasteTitle = components["schemas"]["TasteTitle"];
export type TasteList = components["schemas"]["TasteList"];
export type SeriesStatus = components["schemas"]["SeriesStatus"];
export type PersonDetail = components["schemas"]["PersonDetail"];

export const reader = {
    posterUrl(poster: string) {
        return poster.startsWith("/") ? (items.artworkUrl(poster) ?? undefined) : poster;
    },
    async rate(item_id: number, stars: number | null) {
        const { data, error } = await client.PUT("/api/v1/profile/ratings/{item_id}", {
            params: { path: { item_id } },
            body: { stars },
        });
        if (!data || error) throw new Error("Rating update failed");
        return data.stars;
    },
    async activity(offset: number, limit: number) {
        const { data, error } = await client.GET("/api/v1/profile/activity", { params: { query: { offset, limit } } });
        if (!data || error) throw new Error("Activity unavailable");
        return data;
    },
    async tastes() {
        const { data, error } = await client.GET("/api/v1/profile/tastes");
        if (!data || error) throw new Error("Tastes unavailable");
        return data;
    },
    async saveTastes(body: TasteList) {
        const { data, error, response } = await client.PUT("/api/v1/profile/tastes", { body });
        if (!data || error) throw Object.assign(new Error("Tastes update failed"), { status: response.status });
        return data;
    },
    async search(q: string, language: string, signal: AbortSignal, page = 1, kind: TasteKind = "all") {
        const { data, error } = await client.GET("/api/v1/profile/search", {
            params: { query: { q, language, page, kind } },
            signal,
        });
        if (!data || error) throw new Error("Search failed");
        return data;
    },
    async discover(q: string, language: string, page: number, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/discovery/search", {
            params: { query: { q, language, page } },
            signal,
        });
        if (!data || error) throw new Error("TMDB search unavailable");
        return data;
    },
    async seriesStatuses(ids: number[], signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/discovery/series-status", {
            params: { query: { ids } },
            signal,
        });
        if (!data || error) throw new Error("Series statuses unavailable");
        return data;
    },
    async remoteDetail(
        kind: components["schemas"]["RemoteKind"],
        tmdb_id: number,
        language: string,
        signal: AbortSignal,
    ) {
        const { data, error } = await client.GET("/api/v1/discovery/{kind}/{tmdb_id}", {
            params: { path: { kind, tmdb_id }, query: { language } },
            signal,
        });
        if (!data || error) throw new Error("TMDB title unavailable");
        return data;
    },
    async person(person_id: number, language: string, signal: AbortSignal) {
        const { data, error } = await client.GET("/api/v1/people/{person_id}", {
            params: { path: { person_id }, query: { language } },
            signal,
        });
        if (!data || error) throw new Error("Person unavailable");
        return data;
    },
};

export const tvPairing = {
    async preview(code: string) {
        const { data } = await client.POST("/api/v1/auth/pairing/preview", { body: { code } });
        if (!data) throw new Error("Invalid TV code");
        return data.name;
    },
    async approve(code: string) {
        const { response } = await client.POST("/api/v1/auth/pairing/approve", { body: { code } });
        if (!response.ok) throw new Error("TV pairing failed");
    },
    async devices() {
        const { data } = await client.GET("/api/v1/auth/tv/devices");
        if (!data) throw new Error("Could not load devices");
        return data;
    },
    async revoke(id: string) {
        const { response } = await client.DELETE("/api/v1/auth/tv/devices/{device_id}", {
            params: { path: { device_id: id } },
        });
        if (!response.ok) throw new Error("Could not revoke device");
    },
};

export type WindowsStatus = components["schemas"]["WindowsStatus"];
export const windowsApi = {
    async status() {
        const { data, error } = await client.GET("/api/v1/dashboard/windows");
        if (error) throw new Error("Cannot read Windows integration status");
        return data;
    },
    async configure(body: components["schemas"]["WindowsSettings"], action: "save" | "check" | "install") {
        const { error } = await client.PUT("/api/v1/dashboard/windows", {
            body,
            params: { query: { check: action === "check", install: action === "install" } },
        });
        if (error) throw new Error("Cannot configure updates");
    },
    async connect(body: components["schemas"]["Share"], save: boolean) {
        const { error } = await client.POST("/api/v1/dashboard/windows/shares", { body, params: { query: { save } } });
        if (error) throw new Error("Cannot access network share");
    },
};
export type RemoteConfig = components["schemas"]["RemoteConfig"];
export type RemoteSettings = components["schemas"]["RemoteSettings"];

export const remoteAccess = {
    async preview(signal: AbortSignal) {
        return (await client.POST("/api/v1/remote/preview", { signal })).data;
    },
    async read() {
        return (await client.GET("/api/v1/remote")).data;
    },
    async save(body: RemoteConfig) {
        return (await client.PUT("/api/v1/remote", { body })).data;
    },
    async test() {
        return (await client.POST("/api/v1/remote/test")).data;
    },
};

export type StorageVolume = components["schemas"]["StorageVolume"];

export async function serverStorage(measure = false): Promise<StorageVolume[]> {
    const { data, error } = measure
        ? await client.POST("/api/v1/dashboard/storage/measure")
        : await client.GET("/api/v1/dashboard/storage");
    if (error || !data) throw new Error("Storage diagnostics unavailable");
    return data;
}

type Schema = components["schemas"];
export type PublicIssue = Schema["PublicIssue"];
export type InboxQuery = NonNullable<paths["/api/v1/dashboard/issues"]["get"]["parameters"]["query"]>;
export type IssuePage = Schema["IssuePage"];
export type Notice = Schema["AnnouncementView"];
export type NoticeDraft = Schema["Publish"];
export type IssueEdit = Partial<Schema["Edit"]>;
async function result<T>(request: Promise<{ data?: T; response: Response }>) {
    const { data, response } = await request;
    if (data === undefined || !response.ok) throw new Error(String(response.status));
    return data;
}
export const community = {
    page: (item_id: number) => result(client.GET("/api/v1/items/{item_id}/issues", { params: { path: { item_id } } })),
    mine: () => result(client.GET("/api/v1/users/me/issues")),
    create: (body: Schema["NewIssue"]) => result(client.POST("/api/v1/issues", { body })),
    respond: (issue_id: number, body: Schema["Feedback"]) =>
        result(
            client.POST(body.corrected ? "/api/v1/issues/{issue_id}/verify" : "/api/v1/issues/{issue_id}/confirm", {
                params: { path: { issue_id } },
                body,
            }),
        ),
    inbox: (query: InboxQuery) => result(client.GET("/api/v1/dashboard/issues", { params: { query } })),
    detail: (issue_id: number) =>
        result(client.GET("/api/v1/dashboard/issues/{issue_id}", { params: { path: { issue_id } } })),
    edit: (issue_id: number, body: IssueEdit) =>
        result(
            client.PATCH("/api/v1/dashboard/issues/{issue_id}", {
                params: { path: { issue_id } },
                body: { note: "", ...body },
            }),
        ),
    accounts: () => result(client.GET("/api/v1/dashboard/community/accounts")),
    notices: () => result(client.GET("/api/v1/announcements")),
    seen: (notice_id: number, revision: number) =>
        result(
            client.PUT("/api/v1/announcements/{notice_id}/receipt", {
                params: { path: { notice_id }, query: { revision } },
            }),
        ),
    manage: () => result(client.GET("/api/v1/dashboard/announcements")),
    publish: (body: NoticeDraft, notice_id?: number) =>
        result(client.POST("/api/v1/dashboard/announcements", { params: { query: { notice_id } }, body })),
};
export const reportTargets = (item_id: number, skip = 0) =>
    result(client.GET("/api/v1/items/{item_id}/report-targets", { params: { path: { item_id }, query: { skip } } }));

export type SegmentConfig = Schema["AnalysisConfig"];
export type SegmentStatus = Schema["AnalysisStatus"];
export type SegmentAction = "pause" | "resume" | "retry" | "missing" | "rescan";
export const segmentsApi = {
    analyze: (item_id: number) =>
        result(client.POST("/api/v1/dashboard/segments/items/{item_id}", { params: { path: { item_id } } })),
    status: (signal?: AbortSignal) => result(client.GET("/api/v1/dashboard/segments", { signal })),
    update: (body: SegmentConfig) =>
        result(client.PUT("/api/v1/dashboard/segments", { body, params: { query: { action: "settings" } } })),
    control: (action: SegmentAction, kind: "intro" | "credits") =>
        result(client.POST("/api/v1/dashboard/segments/{action}", { params: { path: { action }, query: { kind } } })),
    preferences: () => result(client.GET("/api/v1/profile/skipping")),
    save: (body: Schema["SkipPreferences"]) => result(client.PUT("/api/v1/profile/skipping", { body })),
};
