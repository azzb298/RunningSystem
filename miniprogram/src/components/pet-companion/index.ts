import { session, message } from "../../services/api";
import { Pet, PetEvent, getPetState, getPetEvents, getPetCollection, petView, eventText, formatPetDate } from "../../services/pets";

Component({
  properties: { enabled: Boolean, refreshKey: Number },
  data: {
    generation: 0, collectionGeneration: 0, owner: "", loading: false, error: "",
    pet: null as Pet | null, view: petView(null, new Date().toISOString()),
    sheetOpen: false, tab: "pet", prototype: false, authenticated: false,
    collection: [] as Array<Pet & { dateText: string }>, nextOffset: null as number | null,
    collectionLoading: false, collectionError: "", notice: "", imageFailed: false,
  },
  observers: {
    "enabled, refreshKey": function (enabled: boolean) {
      if (enabled) void this.refresh();
      else this.reset();
    },
  },
  pageLifetimes: {
    show() { if (this.properties.enabled) void this.refresh(); },
    hide() { this.close(); this.reset(); },
  },
  lifetimes: { detached() { this.close(); this.reset(); } },
  methods: {
    noop() {},
    reset() {
      this.close();
      this.setData({ generation: this.data.generation + 1, collectionGeneration: this.data.collectionGeneration + 1,
        pet: null, owner: "", authenticated: false, loading: false, error: "", notice: "",
        collection: [], nextOffset: null, collectionError: "", collectionLoading: false,
        view: petView(null, new Date().toISOString()) });
    },
    isCurrent(generation: number, owner: string) {
      if (this.data.generation !== generation) return false;
      if (session()?.subject_id !== owner) { this.reset(); return false; }
      return this.properties.enabled;
    },
    async refresh() {
      const owner = session()?.subject_id || "";
      const generation = this.data.generation + 1;
      const changed = this.data.owner !== owner;
      this.setData({ generation, owner, authenticated: !!owner, error: "", loading: !!owner,
        ...(changed ? { pet: null, collection: [], nextOffset: null, notice: "", view: petView(null, new Date().toISOString()) } : {}) });
      if (!owner) { this.close(); return; }
      try {
        const state = await getPetState();
        if (!this.isCurrent(generation, owner)) return;
        this.setData({ pet: state.current, view: petView(state.current, state.as_of), prototype: state.prototype, imageFailed: false, loading: false });
        // Event failure does not turn successfully loaded state into an empty pet.
        try {
          const events = await getPetEvents();
          if (!this.isCurrent(generation, owner)) return;
          const key = `pet-seen:v1:${owner}`;
          const seen = (wx.getStorageSync(key) || []) as string[];
          const fresh = events.items.filter((e: PetEvent) => !seen.includes(e.id));
          const notice = fresh.length ? eventText(fresh[0]) : this.data.notice;
          this.setData({ notice });
          wx.setStorageSync(key, [...new Set([...events.items.map(e => e.id), ...seen])].slice(0, 100));
        } catch {
          if (session()?.subject_id !== owner) this.reset();
          /* Event failures alone do not block the state or running entry. */
        }
      } catch (error) {
        if (!this.isCurrent(generation, owner)) return;
        this.setData({ error: message(error), loading: false });
      }
    },
    open() {
      if (!session()) { this.triggerEvent("signin"); return; }
      if (!this.properties.enabled) return;
      this.setData({ sheetOpen: true, tab: "pet" });
      this.triggerEvent("overlaychange", { open: true });
      wx.hideTabBar({ animation: false, success: () => { if (!this.data.sheetOpen) wx.showTabBar({ animation: false }); } });
      void this.refresh();
    },
    close() {
      if (!this.data.sheetOpen) return;
      this.setData({ sheetOpen: false, tab: "pet", collectionGeneration: this.data.collectionGeneration + 1, collectionLoading: false });
      this.triggerEvent("overlaychange", { open: false });
      wx.showTabBar({ animation: false });
    },
    backToPet() { this.setData({ tab: "pet" }); },
    async showCollection() {
      this.setData({ tab: "collection" });
      await this.loadCollection(true);
    },
    async moreCollection() { await this.loadCollection(false); },
    async retryCollection() { await this.loadCollection(this.data.collection.length === 0); },
    async loadCollection(reset: boolean) {
      if (this.data.collectionLoading || !this.data.sheetOpen) return;
      const owner = session()?.subject_id;
      if (!owner || owner !== this.data.owner) return;
      if (!reset && this.data.nextOffset === null) return;
      const generation = this.data.collectionGeneration + 1;
      this.setData({ collectionGeneration: generation, collectionLoading: true, collectionError: "" });
      try {
        const page = await getPetCollection(reset ? 0 : this.data.nextOffset!);
        if (session()?.subject_id !== owner) { this.reset(); return; }
        if (generation !== this.data.collectionGeneration || !this.data.sheetOpen) return;
        const rows = page.items.map(p => ({ ...p, dateText: formatPetDate(p.archived_at) }));
        this.setData({ collection: reset ? rows : [...this.data.collection, ...rows], nextOffset: page.next_offset });
      } catch (error) {
        if (session()?.subject_id !== owner) { this.reset(); return; }
        if (generation === this.data.collectionGeneration) this.setData({ collectionError: message(error) });
      } finally {
        if (generation === this.data.collectionGeneration) this.setData({ collectionLoading: false });
      }
    },
    imageError() { this.setData({ imageFailed: true }); },
  },
});
