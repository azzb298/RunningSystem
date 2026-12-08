import { request, session, message, toast } from "../../services/api";
type Profile = {
  school_id: string | null;
  height_cm: number | null;
  weight_kg: number | null;
  goal: string | null;
  experience: string | null;
  source: string;
  updated_at: string;
};
Page({
  data: {
    invitation: "",
    courses: [] as Array<{ id: string; name: string; class_name: string }>,
    error: "",
    loading: false,
    schools: [] as Array<{ id: string; name: string; is_demo: boolean }>,
    schoolNames: ["暂不选择"],
    schoolIndex: 0,
    height: "",
    weight: "",
    goal: "",
    experience: "",
    experienceIndex: 0,
    experienceNames: ["暂不填写", "刚开始", "经常跑步", "较有经验"],
    source: "自填，可跳过",
  },
  onLoad() {
    void this.load();
  },
  async load() {
    try {
      if (!session()) throw new Error("请先在跑步页登录");
      const [p, s, courses] = await Promise.all([
        request<Profile>("GET", "/me/profile"),
        request<{
          items: Array<{ id: string; name: string; is_demo: boolean }>;
        }>("GET", "/schools?limit=100"),
        request<{ items: Array<{ id: string; name: string; class_name: string }> }>("GET", "/me/courses"),
      ]);
      this.setData({
        courses: courses.items,
        schools: s.items,
        schoolNames: [
          "暂不选择",
          ...s.items.map((s) => (s.is_demo ? "DEMO · " : "") + s.name),
        ],
        schoolIndex: s.items.findIndex((s) => s.id === p.school_id) + 1,
        height: p.height_cm === null ? "" : String(p.height_cm),
        weight: p.weight_kg === null ? "" : String(p.weight_kg),
        goal: p.goal || "",
        experience: p.experience || "",
        experienceIndex: ["", "beginner", "regular", "experienced"].indexOf(
          p.experience || "",
        ),
        source: p.source + " · " + p.updated_at,
      });
    } catch (e) {
      this.setData({ error: message(e) });
    }
  },
  experienceChange(e: WechatMiniprogram.PickerChange) {
    this.setData({
      experienceIndex: Number(e.detail.value),
      experience: ["", "beginner", "regular", "experienced"][
        Number(e.detail.value)
      ],
    });
  },
  input(e: WechatMiniprogram.Input) {
    this.setData({ [e.currentTarget.dataset.field]: e.detail.value });
  },
  school(e: WechatMiniprogram.PickerChange) {
    this.setData({ schoolIndex: Number(e.detail.value) });
  },
  async joinCourse() {
    this.setData({ loading: true, error: "" });
    try {
      await request("POST", "/me/course-invitations:accept", { invitation_token: this.data.invitation.trim() });
      this.setData({ invitation: "" });
      await this.load();
      toast(new Error("已加入课程"));
    } catch (e) { this.setData({ error: message(e) }); }
    finally { this.setData({ loading: false }); }
  },
  async save() {
    this.setData({ loading: true, error: "" });
    try {
      const h = this.data.height === "" ? null : Number(this.data.height),
        w = this.data.weight === "" ? null : Number(this.data.weight);
      if (
        (h !== null && !Number.isFinite(h)) ||
        (w !== null && !Number.isFinite(w))
      )
        throw new Error("请输入有效数字");
      await request("POST", "/me/profile:update", {
        school_id: this.data.schools[this.data.schoolIndex - 1]?.id || null,
        height_cm: h,
        weight_kg: w,
        goal: this.data.goal || null,
        experience: this.data.experience || null,
      });
      toast(new Error("已保存，可返回跑步页"));
      await this.load();
    } catch (e) {
      this.setData({ error: message(e) });
    } finally {
      this.setData({ loading: false });
    }
  },
});
