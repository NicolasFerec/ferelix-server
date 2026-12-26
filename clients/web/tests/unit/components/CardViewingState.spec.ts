import { flushPromises, mount } from "@vue/test-utils";
import { expect, it, vi } from "vitest";
import { items } from "@/api/client";
import ItemCard from "@/components/ItemCard.vue";
import MediaCard from "@/components/MediaCard.vue";

vi.mock("@/api/client", () => ({
    items: { continuation: vi.fn(), artworkUrl: (url?: string) => url ?? null },
    media: { getThumbnailUrl: () => "/thumbnail" },
}));
const cardState = { watched: false, state_revision: 0, availability: "available" };
const global = { stubs: { RouterLink: { props: ["to"], template: "<a><slot/></a>" }, WatchStateMenu: true } };
it("uses server segment progress independently from physical file position", () => {
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 1,
                kind: "episode",
                title: "Episode",
                position_seconds: 2500,
                duration_seconds: 5000,
                progress_percent: 25,
                tmdb_score: 8.267,
                resume_active: true,
                watched: true,
                availability: "available",
            } as never,
        },
        global,
    });
    expect(view.get('[role="progressbar"]').attributes("aria-valuenow")).toBe("25");
    const badge = view.get('[role="img"][aria-label="mediaDetail.watched"]');
    expect(badge.classes()).toEqual(expect.arrayContaining(["top-2", "right-2"]));
    expect(view.get("a").attributes("aria-label")).toBe("Episode · mediaDetail.watched");
    const menu = view.get("watch-state-menu-stub").element.parentElement;
    expect(Array.from(menu?.classList ?? [])).toEqual(
        expect.arrayContaining(["absolute", "bottom-1", "left-1", "right-1"]),
    );
    expect(menu?.parentElement?.classList.contains("group/poster")).toBe(true);
    expect(view.get('img[alt="TMDB"]').attributes("src")).toMatch(/^data:image\/svg\+xml,/);
    expect(view.get('img[alt="TMDB"]').element.parentElement?.textContent).toContain("83%");
    expect(view.findAll("a")[0].find('img[alt="TMDB"]').exists()).toBe(false);
    expect(view.get("p").text()).toContain("83%");
    view.unmount();
});
it("hides progress for an unavailable or ambiguous resume without hiding watched state", () => {
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 1,
                kind: "episode",
                title: "Episode",
                progress_percent: 90,
                resume_active: false,
                watched: true,
                availability: "available",
            } as never,
        },
        global,
    });
    expect(view.find('[role="progressbar"]').exists()).toBe(false);
    const badge = view.get('[role="img"][aria-label="mediaDetail.watched"]');
    expect(badge.classes()).toEqual(expect.arrayContaining(["top-2", "right-2"]));
    expect(view.get("a").attributes("aria-label")).toBe("Episode · mediaDetail.watched");
    const menu = view.get("watch-state-menu-stub").element.parentElement;
    expect(Array.from(menu?.classList ?? [])).toEqual(
        expect.arrayContaining(["absolute", "bottom-1", "left-1", "right-1"]),
    );
    expect(menu?.parentElement?.classList.contains("group/poster")).toBe(true);
    expect(view.find('img[alt="TMDB"]').exists()).toBe(false);
    view.unmount();
});
it("shows actual rewatch progress on physical recommendation cards", () => {
    const view = mount(MediaCard, {
        props: {
            mediaFile: {
                id: 1,
                file_name: "Film.mkv",
                tmdb_score: 8.267,
                item_id: 10,
                duration: 1000,
                watched: true,
                user_view: { position_seconds: 250, duration_seconds: 1000, watched: true, resume_active: true },
            } as never,
        },
        global,
    });
    expect(view.get('[role="progressbar"]').attributes("aria-valuenow")).toBe("25");
    expect(view.get('[role="img"][aria-label="mediaDetail.watched"]').classes()).toEqual(
        expect.arrayContaining(["top-2", "right-2"]),
    );
    const menu = view.get("watch-state-menu-stub").element.parentElement;
    expect(Array.from(menu?.classList ?? [])).toEqual(
        expect.arrayContaining(["absolute", "bottom-1", "left-1", "right-1"]),
    );
    expect(menu?.parentElement?.classList.contains("group/poster")).toBe(true);
    const links = view.findAll("a");
    expect(links[0].attributes("aria-label")).toBe("Film · mediaDetail.watched");
    const [poster, play, title] = view.findAllComponents(global.stubs.RouterLink);
    expect(poster.props("to")).toEqual(title.props("to"));
    expect(poster.props("to")).toMatchObject({ name: "item-detail", params: { id: "10" } });
    expect(play.props("to")).toMatchObject({ name: "player", params: { id: "1" } });
    expect(links[1].attributes("aria-label")).toBe("mediaDetail.resume · Film");
    expect(links[2].attributes("aria-label")).toBe("Film · mediaDetail.watched");
    expect(links[2].get("h3").text()).toBe("Film");
    expect(view.get('img[alt="TMDB"]').element.parentElement?.textContent).toContain("83%");
    expect(view.findAll("a")[0].find('img[alt="TMDB"]').exists()).toBe(false);
    expect(view.get("p").text()).toContain("83%");
    view.unmount();
});

it("keeps films black without an image request and uses landscape episode slots", () => {
    const view = mount(MediaCard, { props: { mediaFile: { id: 8, file_name: "New.mkv" } as never }, global });
    expect(view.find("img").exists()).toBe(false);
    expect(view.get(".bg-black").classes()).toContain("aspect-2/3");
    view.unmount();
    const episode = mount(ItemCard, {
        props: { item: { ...cardState, id: 1, title: "Test", kind: "episode" } as never },
        global,
    });
    expect(episode.get(".bg-black").classes()).toContain("aspect-video");
    episode.unmount();
});

it("plays an episode at its segment position while its title links to details", () => {
    const returnTo = "/library/1?page=3";
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 32,
                kind: "episode",
                title: "Episode",
                availability: "available",
                playable_file_id: 8,
                position_seconds: 1200,
            } as never,
            returnTo,
        },
        global,
    });
    const [poster, play, detail] = view.findAllComponents(global.stubs.RouterLink);
    expect(poster.props("to")).toEqual(detail.props("to"));
    expect(play.element.closest("a a")).toBeNull();
    expect(play.props("to")).toEqual({
        name: "player",
        params: { id: "8" },
        query: { item: "32", position: "1200", returnTo },
    });
    expect(detail.props("to")).toEqual({
        name: "item-detail",
        params: { id: "32" },
        state: { previewId: 32, previewKind: "episode" },
        query: { returnTo },
    });
    expect(detail.find("h3").exists()).toBe(true);
    expect(poster.find("h3").exists()).toBe(false);
    view.unmount();
});

it("keeps unavailable artwork linked to details without a play affordance", () => {
    const view = mount(ItemCard, {
        props: { item: { ...cardState, id: 12, kind: "movie", title: "Film", availability: "missing" } as never },
        global,
    });
    expect(view.findComponent(global.stubs.RouterLink).props("to")).toMatchObject({ name: "item-detail" });
    expect(view.findComponent({ name: "PosterOverlay" }).exists()).toBe(false);
    expect(view.find("svg[aria-hidden=true]").exists()).toBe(true);
    expect(view.get(".poster-banner").text()).toBe("Unavailable");
    expect(view.get(".poster-banner").classes()).toContain("text-orange-300");
    view.unmount();
});

it.each(["ready", "unknown_order"])("resolves series playback on demand for %s", async (status) => {
    const push = vi.fn();
    vi.mocked(items.continuation)
        .mockReset()
        .mockResolvedValue({
            status,
            item: { ...cardState, id: 32 },
            media_file_id: 8,
            position_seconds: 123,
        } as never);
    const view = mount(ItemCard, {
        props: {
            item: { ...cardState, id: 12, kind: "series", title: "Show", availability: "available" } as never,
            returnTo: "/library/1",
        },
        global: { ...global, mocks: { $router: { push } } },
    });
    expect(items.continuation).not.toHaveBeenCalled();
    await view.get("button").trigger("click");
    await flushPromises();
    expect(items.continuation).toHaveBeenCalledWith(12, "continue", expect.any(AbortSignal));
    expect(push).toHaveBeenCalledWith(
        status === "ready"
            ? { name: "player", params: { id: "8" }, query: { item: "32", position: "123", returnTo: "/library/1" } }
            : {
                  name: "item-detail",
                  params: { id: "12" },
                  state: { previewId: 12, previewKind: "series" },
                  query: { returnTo: "/library/1" },
              },
    );
    view.unmount();
});

it.each([
    [7200, "2h00"],
    [7500, "2h05"],
    [8820, "2h27"],
    [2700, "45m"],
])("places the score after the year and compact duration for %i seconds", (duration, label) => {
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 1,
                title: "Test",
                kind: "movie",
                year: 1999,
                duration_seconds: duration,
                tmdb_score: 8.267,
                availability: "available",
            } as never,
        },
        global,
    });
    expect(
        view
            .get("p")
            .findAll("span")
            .map((node) => node.text()),
    ).toEqual(["1999", label, "83%"]);
    view.unmount();
});

it("shows the local series status once and clears it when the association changes", async () => {
    const item = { ...cardState, id: 24, title: "HAPPY!", kind: "series", watched: true };
    const view = mount(ItemCard, {
        props: { item: { ...item, series_status: "canceled" } as never },
        slots: { poster: '<span class="fallback">Remote status</span>' },
        global,
    });
    expect(view.get(".series-status").text()).toBe("items.seriesStatus.canceled");
    expect(view.find(".fallback").exists()).toBe(false);
    expect(view.find('[aria-label="mediaDetail.watched"]').exists()).toBe(true);
    await view.setProps({ item: { ...item, series_status: null } as never });
    expect(view.find(".series-status").exists()).toBe(false);
    expect(view.find(".fallback").exists()).toBe(true);
    view.unmount();
});

it("uses the series portrait and title for a resumed episode", () => {
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 7,
                kind: "episode",
                title: "Pilot",
                poster_url: "/still.jpg",
                series_preview: { title: "Happy!", poster_url: "/series.jpg" },
                release_date: "2017-12-06",
                tmdb_score: 7.6,
                duration_seconds: 6000,
                position_seconds: 1200,
                remaining_seconds: 2690,
                resume_active: true,
                progress_percent: 16,
                episode_number: 1,
                season_number: 1,
            } as never,
            resumeRow: true,
        },
        global,
    });
    expect(view.get("h3").text()).toBe("Happy!");
    expect(view.find("time").exists()).toBe(false);
    expect(view.find('img[alt="TMDB"]').exists()).toBe(false);
    expect(
        view
            .get("p")
            .findAll("span")
            .map((node) => node.text()),
    ).toEqual(["items.episodeNumber", "45 min left"]);
    expect(view.get("a").classes()).toContain("aspect-2/3");
    expect(view.get("img").attributes("src")).toBe("/series.jpg");
    expect(view.get('[role="progressbar"]').attributes("aria-valuenow")).toBe("16");
    view.unmount();
});

it("keeps the air date on the episode inside its season", () => {
    const view = mount(ItemCard, {
        props: {
            item: { ...cardState, id: 7, kind: "episode", title: "Pilot", release_date: "2017-12-06" } as never,
            seasonContext: true,
        },
        global,
    });
    expect(view.get("time").attributes("datetime")).toBe("2017-12-06");
    view.unmount();
});

it("shows a resumed movie's remaining minute only in the resume row", async () => {
    const view = mount(ItemCard, {
        props: {
            item: {
                ...cardState,
                id: 8,
                kind: "movie",
                title: "Test",
                year: 1999,
                duration_seconds: 7200,
                position_seconds: 7141,
                resume_active: true,
                tmdb_score: 8.3,
            } as never,
            resumeRow: true,
        },
        global,
    });
    const details = () =>
        view
            .get("p")
            .findAll("span")
            .map((node) => node.text());
    expect(details()).toEqual(["1999", "1 min left"]);
    await view.setProps({ resumeRow: false });
    expect(details()).toEqual(["1999", "2h00", "83%"]);
    view.unmount();
});

it("shows a series portrait and the episode number for a saved episode on home", () => {
    const view = mount(MediaCard, {
        props: {
            mediaFile: {
                id: 8,
                file_name: "Episode.mkv",
                item_id: 17,
                item_kind: "episode",
                title: "Pilot",
                season_number: 8,
                episode_number: 2,
                poster_url: "/still.jpg",
                series_preview: { title: "Outlander", poster_url: "/series.jpg" },
            } as never,
        },
        global,
    });
    expect(view.get("h3").text()).toBe("Outlander");
    expect(view.get("p").text()).toContain("items.episodeNumber");
    expect(view.get("a").classes()).toContain("aspect-2/3");
    expect(view.get("img").attributes("src")).toBe("/series.jpg");
    view.unmount();
});
