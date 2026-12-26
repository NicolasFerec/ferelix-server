import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, expect, it, vi } from "vitest";
import { ref } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { items, segmentsApi } from "@/api/client";
import SeasonTab from "@/components/SeasonTab.vue";

const admin = ref(false);
vi.mock("@/composables/useUser", () => ({ useUser: () => ({ isAdmin: admin }) }));
vi.mock("@/api/client", () => ({
    items: { bulkWatched: vi.fn() },
    segmentsApi: { analyze: vi.fn() },
}));
let wrapper: VueWrapper;
afterEach(() => {
    wrapper?.unmount();
    admin.value = false;
    vi.useRealTimers();
    vi.resetAllMocks();
});

async function open(watched = false) {
    const router = createRouter({
        history: createMemoryHistory(),
        routes: [{ path: "/", component: { template: "<div/>" } }],
    });
    await router.push("/?season=1&page=2");
    const view = mount(SeasonTab, {
        props: {
            season: { id: 8, kind: "season", title: "Season eight", watched, state_revision: 2 } as never,
            selected: false,
        },
        global: {
            plugins: [router],
            stubs: {
                Teleport: { props: ["to"], template: "<slot/>" },
                ModalDialog: { template: "<div><slot/><slot name='footer'/></div>" },
            },
        },
    });
    wrapper = view;
    return { view, router };
}

it("navigates on a short click and cancels the hold when dragging", async () => {
    const { view, router } = await open();
    vi.useFakeTimers();
    const tab = view.get("a");
    await tab.trigger("pointerdown", { isPrimary: true, button: 0, clientX: 0, clientY: 0 });
    await tab.trigger("pointermove", { clientX: 20, clientY: 0 });
    await vi.advanceTimersByTimeAsync(550);
    expect(view.find("fieldset").exists()).toBe(false);
    await tab.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.query).toEqual({ season: "8" });
});

it.each([true, false])("previews the opposite state for the pressed season when watched=%s", async (watched) => {
    const { view, router } = await open(watched);
    vi.mocked(items.bulkWatched).mockResolvedValue({ count: 5, revision_token: "ok" } as never);
    await view.get("a").trigger("contextmenu");
    expect(view.findAll("fieldset button")).toHaveLength(1);
    await view.get(".watch-state-action").trigger("click");
    await flushPromises();
    expect(items.bulkWatched).toHaveBeenCalledWith(8, !watched);
    expect(router.currentRoute.value.query.season).toBe("1");
});

it("queues the held season without switching tabs", async () => {
    admin.value = true;
    vi.mocked(segmentsApi.analyze).mockResolvedValue({ intro: 8, credits: 8 });
    const { view, router } = await open();
    vi.useFakeTimers();
    const tab = view.get("a");
    await tab.trigger("pointerdown", { isPrimary: true, button: 0, clientX: 0, clientY: 0 });
    await vi.advanceTimersByTimeAsync(550);
    await tab.trigger("pointerup");
    await tab.trigger("click", { detail: 1 });
    await view.get("fieldset button:last-child").trigger("click");
    await flushPromises();
    expect(segmentsApi.analyze).toHaveBeenCalledWith(8);
    expect(router.currentRoute.value.query.season).toBe("1");
});
