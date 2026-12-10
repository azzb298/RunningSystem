<script setup lang="ts">
import { ref } from "vue";
import ManagementPanel from "./ManagementPanel.vue";
import MarkPanel from "./MarkPanel.vue";
import OrganizationPanel from "./OrganizationPanel.vue";
import { createPublishAttempt } from "./campusPublish";
import { publishSummary } from "./publishSummary";
type Catalog = {
  username: string;
  role: string;
  schools: Array<{ id: string; name: string }>;
  venues: Venue[];
  plans: Plan[];
};
type Venue = {
  id: string;
  school_id: string;
  name: string;
  opening_status: string;
  external_access: string;
  is_demo: boolean;
  verified: boolean;
  source_note: string | null;
  entrance: unknown;
  boundary: unknown;
  lap_config: unknown;
  opening_hours: unknown;
  notices: Array<{ message: string; ends_at: string }>;
};
type TaskScope = { audience: string; course_ids: string[]; starts_on: string; ends_on: string };
type TaskDraft = { id: string; rules: Record<string, unknown>; scope: TaskScope; expected_version: number; created_at: string };
type Plan = {
  school_id: string;
  id: string;
  name: string;
  versions: Array<{
    id: string;
    version: number;
    rules: Record<string, unknown>;
    scope?: TaskScope;
  }>;
};
type Run = {
  id: string;
  mode: string;
  state: string;
  started_at: string;
  statistics: { effective_distance_m: number; quality_flags: string[] } | null;
  validity: { status: string; reasons: string[] };
  decision: unknown;
  snapshot: unknown;
};
type Audit = {
  id: string;
  action: string;
  reason: string;
  created_at: string;
  resource_id: string;
};
const enabledPlans = ref(false);
const token = ref(sessionStorage.getItem("running-admin") || ""),
  username = ref("demo-school-a"),
  password = ref(""),
  busy = ref(false),
  error = ref(""),
  notice = ref(""),
  tab = ref("venues"),
  catalog = ref<Catalog | null>(null);
const venue = ref<Venue | null>(null),
  geometry = ref(""),
  closure = ref({
    message: "",
    starts_at: "",
    ends_at: "",
    closes_venue: true,
  });
const school = ref(""),
  newPlan = ref(""),
  planId = ref(""),
  rules = ref(""),
  runs = ref<Run[]>([]),
  nextRun = ref<number | null>(0),
  onlyReview = ref(false);
const selected = ref<Run | null>(null),
  reviews = ref<unknown>(null),
  points = ref<unknown[]>([]),
  nextPoint = ref<number | null>(0),
  reason = ref(""),
  audits = ref<Audit[]>([]),
  nextAudit = ref<number | null>(0);
const publishAttempt = createPublishAttempt();
const editingVersion = ref(0);
const taskScope = ref<TaskScope>({ audience: 'school', course_ids: [], starts_on: '', ends_on: '' });
const taskCourses = ref<Array<{id:string;school_id:string;name:string;class_name:string}>>([]);
const taskDrafts = ref<TaskDraft[]>([]);
const draftAttempt = createPublishAttempt();
async function loadTaskOptions() {
  let offset:number|null=0; const all:typeof taskCourses.value=[];
  while(offset!==null){ const r:{items:typeof all;next_offset:number|null}=await api('GET',`/admin/courses?limit=100&offset=${offset}`);all.push(...r.items);offset=r.next_offset; }
  taskCourses.value=all;
  const drafts=await api<{items:TaskDraft[]}>('GET',`/admin/campus-plans/${planId.value}/drafts?limit=100`);taskDrafts.value=drafts.items;
}
function saveTaskDraft(){void action(async()=>{const body=draftAttempt.request(planId.value,editingVersion.value,JSON.parse(rules.value),taskScope.value);await api('POST',`/admin/campus-plans/${planId.value}/drafts`,body);await loadTaskOptions();notice.value='草稿已保存，尚未发布。';});}
function useTaskDraft(d:TaskDraft){rules.value=pretty(d.rules);taskScope.value={audience:d.scope.audience,course_ids:[...d.scope.course_ids],starts_on:d.scope.starts_on,ends_on:d.scope.ends_on};editingVersion.value=d.expected_version;publishAttempt.reset();draftAttempt.reset();}

const pretty = (v: unknown) => JSON.stringify(v, null, 2);
async function api<T>(
  method: string,
  path: string,
  data?: unknown,
): Promise<T> {
  const r = await fetch("http://127.0.0.1:8000/api/v1" + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token.value ? { Authorization: "Bearer " + token.value } : {}),
    },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const v = await r.json();
  if (!r.ok) {
    if (r.status === 401) {
      token.value = "";
      sessionStorage.removeItem("running-admin");
    }
    throw new Error(v.error?.message || "请求失败");
  }
  return v;
}
async function action(work: () => Promise<void>) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await work();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
async function load() {
  const caps = await api<{ features: { plans: boolean } }>("GET", "/capabilities");
  enabledPlans.value = caps.features.plans;
  catalog.value = await api("GET", "/admin/catalog");
  school.value = catalog.value!.schools[0]?.id || "";
  if (catalog.value!.role === "teacher") { tab.value = "runs"; await loadRuns(true); }
}
function login() {
  void action(async () => {
    const r = await api<{ access_token: string }>("POST", "/auth/admin", {
      username: username.value,
      password: password.value,
    });
    publishAttempt.reset();
    token.value = r.access_token;
    password.value = "";
    sessionStorage.setItem("running-admin", token.value);
    await load();
  });
}
function logout() {
  publishAttempt.reset();
  void action(async () => {
    await api("POST", "/auth/logout");
    token.value = "";
    catalog.value = null;
    runs.value = [];
    selected.value = null;
    points.value = [];
    sessionStorage.removeItem("running-admin");
  });
}
function editVenue(v: Venue) {
  venue.value = JSON.parse(JSON.stringify(v));
  geometry.value = pretty({
    entrance: v.entrance,
    boundary: v.boundary,
    lap_config: v.lap_config,
    opening_hours: v.opening_hours,
  });
}
function addVenue() {
  editVenue({
    id: "",
    school_id: school.value,
    name: "",
    opening_status: "unknown",
    external_access: "unknown",
    is_demo: false,
    verified: false,
    source_note: null,
    entrance: { latitude: 0, longitude: 0 },
    boundary: [],
    lap_config: null,
    opening_hours: [],
    notices: [],
  });
}
function saveVenue() {
  void action(async () => {
    const v = venue.value;
    if (!v) return;
    await api(
      v.id ? "PUT" : "POST",
      "/admin/venues" + (v.id ? "/" + v.id : ""),
      {
        school_id: v.school_id,
        name: v.name,
        coordinate_system: "GCJ02",
        opening_status: v.opening_status,
        external_access: v.external_access,
        verified: v.verified,
        source_note: v.source_note,
        ...JSON.parse(geometry.value),
      },
    );
    venue.value = null;
    await load();
    notice.value = "场地已保存。";
  });
}
function closeVenue() {
  void action(async () => {
    if (!venue.value?.id) throw new Error("请先保存场地");
    await api("POST", `/admin/venues/${venue.value.id}/notices`, {
      ...closure.value,
      starts_at: new Date(closure.value.starts_at).toISOString(),
      ends_at: new Date(closure.value.ends_at).toISOString(),
    });
    venue.value = null;
    await load();
    notice.value = "时段通知已保存。";
  });
}
function choosePlan() {
  const p = catalog.value?.plans.find((p) => p.id === planId.value);
  editingVersion.value = p?.versions[0]?.version || 0;
  publishAttempt.reset();
  draftAttempt.reset();
  taskScope.value = p?.versions[0]?.scope
    ? { audience: p.versions[0].scope.audience, course_ids: [...p.versions[0].scope.course_ids], starts_on: p.versions[0].scope.starts_on, ends_on: p.versions[0].scope.ends_on }
    : { audience: "school", course_ids: [], starts_on: "", ends_on: "" };
  taskDrafts.value = [];
  if (planId.value) void action(loadTaskOptions);
  rules.value = pretty(
    p?.versions[0]?.rules || {
      recognized_venue_ids: [],
      min_distance_m: 1000,
      min_laps: 0,
      min_pace_s_per_km: null,
      max_pace_s_per_km: null,
      daily_limit: 1,
      timing_basis: "elapsed",
      distance_basis: "gps",
      lap_length_m: null,
      requires_uninterrupted: false,
      time_windows: [{ start_minute: 0, end_minute: 1440 }],
      days_of_week: [1, 2, 3, 4, 5, 6, 7],
      target_runs: 10,
      target_distance_m: null,
    },
  );
}
function createPlan() {
  void action(async () => {
    const p = await api<{ id: string }>("POST", "/admin/campus-plans", {
      school_id: school.value,
      name: newPlan.value,
    });
    await load();
    planId.value = p.id;
    choosePlan();
    notice.value = "计划已创建，请配置并发布首个版本。";
  });
}
function reloadPlan() {
  void action(async () => {
    if (!confirm("重新载入会替换当前未发布的编辑内容，继续？")) return;
    await load();
    choosePlan();
  });
}
function publish() {
  void action(async () => {
    const body = JSON.parse(rules.value);
    const plan = catalog.value?.plans.find((p) => p.id === planId.value);
    const summary = publishSummary(
      plan?.name || "",
      editingVersion.value,
      body,
      taskScope.value,
      taskCourses.value,
    );
    if (!confirm(`${summary}\n\n确认发布不可变新版本？`)) return;
    const request = publishAttempt.request(planId.value, editingVersion.value, body, taskScope.value);
    await api("POST", `/admin/campus-plans/${planId.value}/versions:publish`, request);
    await load();
    choosePlan();
    notice.value = "新版本已发布，旧版本保留。";
  });
}
let runQueryVersion = 0;
async function loadRuns(reset = false) {
  if (reset) runQueryVersion++;
  const version = runQueryVersion;
  if (reset) {
    runs.value = [];
    nextRun.value = 0;
  }
  if (nextRun.value === null) return;
  const r = await api<{ items: Run[]; next_offset: number | null }>(
    "GET",
    `/admin/runs?needs_review=${onlyReview.value}&limit=20&offset=${nextRun.value}`,
  );
  if (version !== runQueryVersion) return;
  runs.value.push(...r.items);
  nextRun.value = r.next_offset;
}
async function loadPoints() {
  if (!selected.value || nextPoint.value === null) return;
  const r = await api<{ items: unknown[]; next_offset: number | null }>(
    "GET",
    `/admin/runs/${selected.value.id}/points?limit=100&offset=${nextPoint.value}`,
  );
  points.value.push(...r.items);
  nextPoint.value = r.next_offset;
}
function viewRun(r: { id: string }) {
  void action(async () => {
    selected.value = await api("GET", "/admin/runs/" + r.id);
    reviews.value = await api("GET", `/admin/runs/${r.id}/reviews`);
    points.value = [];
    nextPoint.value = 0;
    reason.value = "";
    await loadPoints();
  });
}
async function loadAudits(reset = false) {
  if (reset) {
    audits.value = [];
    nextAudit.value = 0;
  }
  if (nextAudit.value === null) return;
  const r = await api<{ items: Audit[]; next_offset: number | null }>(
    "GET",
    `/admin/audits?limit=20&offset=${nextAudit.value}`,
  );
  audits.value.push(...r.items);
  nextAudit.value = r.next_offset;
}
function switchTab(t: string) {
  tab.value = t;
  void action(async () => {
    if (t === "runs") await loadRuns(true);
    if (t === "audits") await loadAudits(true);
  });
}
if (token.value) void action(load);
</script>
<template>
  <main>
    <header>
      <div>
        <div class="eyebrow">校园跑步 · 管理后台</div>
        <h1>校园跑步管理</h1>
        <p>场地信息、发布规则与异常复核</p>
      </div>
      <button v-if="token" @click="logout" :disabled="busy">退出登录</button>
    </header>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="success" role="status">{{ notice }}</p>
    <section v-if="!token" class="login">
      <h2>管理员登录</h2>
      <form @submit.prevent="login">
        <label
          >用户名<input
            v-model="username"
            autocomplete="username"
            required /></label
        ><label
          >密码<input
            v-model="password"
            type="password"
            autocomplete="current-password"
            required /></label
        ><button class="primary" :disabled="busy">
          {{ busy ? "登录中…" : "登录" }}
        </button>
      </form>
      <p class="muted">DEMO 目录是虚构数据，仅用于开发。</p>
    </section>
    <template v-if="catalog"
      ><div class="scope">
        {{ catalog.username }} · {{ catalog.role }} ·
        {{ catalog.schools.map((s) => s.name).join(" / ") }}
      </div>
      <nav>
        <button
          v-for="[id, label] in [
            ...(catalog.role !== 'teacher' ? [['venues', '场地与通知']] : []),
            ...(enabledPlans && catalog.role !== 'teacher' ? [['plans', '校园计划']] : []),
            ['runs', '跑步记录'],
            ...(catalog.role !== 'teacher' ? [['audits', '操作审计']] : []),
            ['organization', '账号与课程'],
          ]"
          :key="id"
          :class="{ active: tab === id }"
          :aria-pressed="tab === id"
          @click="switchTab(id)"
        >
          {{ label }}
        </button>
      </nav>
      <OrganizationPanel v-if="tab === 'organization'" :api="api" :role="catalog.role" :schools="catalog.schools" />
      <div v-if="tab === 'venues'" class="grid">
        <section>
          <div class="row">
            <h2>授权学校的场地</h2>
            <button @click="addVenue">新增场地</button>
          </div>
          <article v-for="v in catalog.venues" :key="v.id">
            <h3>{{ v.name }} <small v-if="v.is_demo">DEMO</small></h3>
            <p>
              {{ v.opening_status }} · {{ v.external_access }} ·
              {{ v.verified ? "已核实" : "未核实" }}
            </p>
            <p v-for="n in v.notices" :key="n.message">
              {{ n.message }}（至 {{ n.ends_at }}）
            </p>
            <button @click="editVenue(v)">编辑与时段通知</button>
          </article>
          <p v-if="!catalog.venues.length">暂无场地</p>
        </section>
        <section v-if="venue">
          <h2>{{ venue.id ? "编辑场地" : "新增场地" }}</h2>
          <form @submit.prevent="saveVenue">
            <label
              >所属学校<select v-model="venue.school_id" :disabled="!!venue.id">
                <option v-for="s in catalog.schools" :value="s.id" :key="s.id">
                  {{ s.name }}
                </option>
              </select></label
            ><label>名称<input v-model="venue.name" required /></label>
            <div class="row">
              <label
                >开放状态<select v-model="venue.opening_status">
                  <option>open</option>
                  <option>closed</option>
                  <option>unknown</option>
                </select></label
              ><label
                >外校进入<select v-model="venue.external_access">
                  <option>allowed</option>
                  <option>internal</option>
                  <option>unknown</option>
                </select></label
              >
            </div>
            <label
              ><input type="checkbox" v-model="venue.verified" /> 已核实</label
            ><label>来源说明<input v-model="venue.source_note" /></label>
            <details open>
              <summary>GCJ02 入口、边界、四区与开放时段</summary>
              <p class="muted">
                坐标为 latitude / longitude；边界至少 3
                点；四区半径单位米；时间窗为当天分钟 0–1440。未配置四区填 null。
              </p>
              <textarea v-model="geometry" rows="16" spellcheck="false" />
            </details>
            <button class="primary" :disabled="busy">保存场地</button>
          </form>
          <template v-if="venue.id"
            ><h3>新增时段通知</h3>
            <label>理由<input v-model="closure.message" required /></label
            ><label
              >开始（本机时间）<input
                v-model="closure.starts_at"
                type="datetime-local" /></label
            ><label
              >结束（本机时间）<input
                v-model="closure.ends_at"
                type="datetime-local" /></label
            ><label
              ><input v-model="closure.closes_venue" type="checkbox" />
              在此时段关闭场地</label
            ><button @click="closeVenue" :disabled="busy">
              保存通知
            </button></template
          >
        </section>
      </div>
      <div v-if="tab === 'plans'" class="grid">
        <section>
          <h2>校园计划</h2>
          <label
            >学校<select v-model="school">
              <option v-for="s in catalog.schools" :value="s.id" :key="s.id">
                {{ s.name }}
              </option>
            </select></label
          ><label>新计划名称<input v-model="newPlan" maxlength="100" /></label
          ><button @click="createPlan" :disabled="busy || !newPlan">
            创建计划</button
          ><label
            >选择计划<select v-model="planId" @change="choosePlan" :disabled="busy">
              <option value="">请选择</option>
              <option v-for="p in catalog.plans" :value="p.id" :key="p.id">
                {{ p.name }}
              </option>
            </select></label
          >
          <details
            v-for="p in catalog.plans.filter((p) => p.id === planId)"
            :key="p.id"
          >
            <summary>全部已发布版本</summary>
            <details v-for="v in p.versions" :key="v.id">
              <summary>v{{ v.version }} · {{ v.id }}</summary>
              <pre>{{ pretty(v.rules) }}</pre><pre>{{ pretty(v.scope) }}</pre>
            </details>
          </details>
        </section>
        <section v-if="planId">
          <h2>发布新版本</h2>
          <label>任务范围<select v-model="taskScope.audience" @change="taskScope.course_ids=[]" :disabled="busy"><option value="school">全校</option><option value="courses">本校指定课程</option></select></label>
          <label v-if="taskScope.audience==='courses'">课程（可多选）<select v-model="taskScope.course_ids" multiple :disabled="busy"><option v-for="c in taskCourses.filter(c=>c.school_id===catalog?.plans.find(p=>p.id===planId)?.school_id)" :value="c.id" :key="c.id">{{c.name}} · {{c.class_name}}</option></select></label>
          <label>开始日期（北京时间）<input type="date" v-model="taskScope.starts_on" :disabled="busy" /></label><label>结束日期（含当天）<input type="date" v-model="taskScope.ends_on" :disabled="busy" /></label>
          <p>日期和课程范围随版本发布，已开始的运动保留原快照。</p>
          <button :disabled="busy" @click="saveTaskDraft">仅保存草稿</button>
          <details><summary>已保存草稿（最近 100 份）</summary><article v-for="d in taskDrafts" :key="d.id"><p>{{d.created_at}} · 基于 v{{d.expected_version}}</p><button :disabled="busy" @click="useTaskDraft(d)">载入草稿</button></article></details>

          <p class="muted">基于版本 v{{ editingVersion }} 编辑。遇到版本冲突，请重新载入最新规则后编辑。</p>
          <button :disabled="busy" @click="reloadPlan">重新载入最新规则</button>
          <p class="muted">
            编辑规则 JSON；发布后不可修改。min_distance_m
            为米，配速为秒/公里，timing_basis 为 elapsed/moving，distance_basis
            为 gps/laps。
          </p>
          <details>
            <summary>可用场地 ID</summary>
            <p v-for="v in catalog.venues" :key="v.id" class="mono">
              {{ v.name }}：{{ v.id }}
            </p>
          </details>
          <textarea v-model="rules" rows="25" spellcheck="false" :disabled="busy" /><button
            class="primary"
            @click="publish"
            :disabled="busy"
          >
            发布不可变新版本
          </button>
        </section>
      </div>
      <div v-if="tab === 'runs'" class="grid">
        <ManagementPanel :api="api" :schools="catalog.schools" :plans="catalog.plans" @view="viewRun" />
        <section v-if="selected">
          <h2>记录详情</h2>
          <MarkPanel :key="selected.id" :api="api" :run-id="selected.id" />
          <p class="mono">{{ selected.id }}</p>
          <details open>
            <summary>统计</summary>
            <pre>{{ pretty(selected.statistics) }}</pre>
          </details>
          <details open>
            <summary>系统有效性与历史任务判定</summary>
            <pre>{{ pretty(selected.validity) }}</pre>
            <pre>{{ pretty(selected.decision) }}</pre>
          </details>
          <details>
            <summary>旧系统判定与人工审计（只读）</summary>
            <pre>{{ pretty(reviews) }}</pre>
          </details>
          <details>
            <summary>开始时快照（旧规则）</summary>
            <pre>{{ pretty(selected.snapshot) }}</pre>
          </details>
          <details>
            <summary>权限范围内的轨迹点</summary>
            <pre>{{ pretty(points) }}</pre>
            <button
              v-if="nextPoint !== null"
              @click="action(loadPoints)"
              :disabled="busy"
            >
              继续加载轨迹
            </button>
          </details>
          <p class="muted">系统独立判定。旧人工改分入口已停用；管理标记不改变结算。</p>
        </section>
      </div>
      <section v-if="tab === 'audits'">
        <h2>学校操作审计</h2>
        <article v-for="a in audits" :key="a.id">
          <strong>{{ a.action }}</strong>
          <p>{{ a.reason }}</p>
          <p class="muted mono">{{ a.created_at }} · {{ a.resource_id }}</p>
        </article>
        <p v-if="!audits.length">暂无审计记录</p>
        <button
          v-if="nextAudit !== null"
          @click="action(() => loadAudits())"
          :disabled="busy"
        >
          加载更多
        </button>
      </section></template
    >
    <footer>开发环境 · DEMO 不代表真实学校授权。AI 不参与校园成绩复核。</footer>
  </main>
</template>
<style src="./theme.css"></style>
