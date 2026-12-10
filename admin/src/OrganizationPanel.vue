<script setup lang="ts">
import { onMounted, ref } from 'vue';
type Http = <T>(method: string, path: string, data?: unknown) => Promise<T>;
type Course = { id: string; school_id: string; name: string; class_name: string };
const props = defineProps<{ api: Http; role: string; schools: Array<{ id: string; name: string }> }>();
const courses = ref<Course[]>([]), teachers = ref<Array<{ id: string; username: string; role: string }>>([]);
const statuses = ref<Array<{id:string;status:string;expires_at:string;student_id:string|null}>>([]), statusCourse=ref('');
const busy = ref(false), error = ref(''), invitation = ref(''), expires = ref('');
const school = ref(props.schools[0]?.id || ''), teacher = ref(''), name = ref(''), className = ref('');
const username = ref(''), password = ref(''), accountRole = ref('teacher');
async function work(fn: () => Promise<void>) {
  busy.value = true; error.value = '';
  try { await fn(); } catch (e) { error.value = e instanceof Error ? e.message : '操作失败'; }
  finally { busy.value = false; }
}
async function all<T>(path: string): Promise<T[]> {
  const items: T[] = []; let offset: number | null = 0;
  while (offset !== null) {
    const page: { items: T[]; next_offset: number | null } = await props.api('GET', `${path}?limit=100&offset=${offset}`);
    items.push(...page.items); offset = page.next_offset;
  }
  return items;
}
async function load() {
  courses.value = await all<Course>('/admin/courses');
  if (props.role !== 'teacher') teachers.value = (await all<{ id: string; username: string; role: string }>('/admin/accounts')).filter(a => a.role === 'teacher');
}
function createAccount() { void work(async () => {
  await props.api('POST', '/admin/accounts', { school_id: school.value, username: username.value, password: password.value, role: accountRole.value });
  password.value = ''; username.value = ''; await load();
}); }
function createCourse() { void work(async () => {
  await props.api('POST', '/admin/courses', { school_id: school.value, teacher_id: teacher.value, name: name.value, class_name: className.value });
  name.value = ''; className.value = ''; await load();
}); }
function invite(id: string) { void work(async () => {
  const r = await props.api<{ invitation_token: string; expires_at: string }>('POST', `/admin/courses/${id}/invitations`);
  invitation.value = r.invitation_token; expires.value = r.expires_at;
}); }
async function showStatus(id:string){statusCourse.value=id;statuses.value=[];let offset:number|null=0;while(offset!==null){const r:{items:typeof statuses.value;next_offset:number|null}=await props.api('GET',`/admin/courses/${id}/invitations?limit=100&offset=${offset}`);statuses.value.push(...r.items);offset=r.next_offset;}}
function copyInvite(){void work(async()=>{await navigator.clipboard.writeText(invitation.value);});}
onMounted(() => void work(load));
</script>
<template>
  <section>
    <h2>账号与课程</h2>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p class="muted">教师只查看授权课程中加入后的学生记录。场地选择不改变学校归属。</p>
    <template v-if="role !== 'teacher'">
      <label>学校<select v-model="school"><option v-for="s in schools" :key="s.id" :value="s.id">{{ s.name }}</option></select></label>
      <form v-if="role === 'school_super' || role === 'platform'" @submit.prevent="createAccount">
        <h3>创建学校账号</h3>
        <label>账号<input v-model="username" minlength="3" maxlength="80" pattern="[a-zA-Z0-9_-]+" required /></label>
        <label>初始密码<input v-model="password" type="password" minlength="12" maxlength="128" autocomplete="new-password" required /></label>
        <label>角色<select v-model="accountRole"><option value="teacher">教师</option><option value="school">学校管理员</option></select></label>
        <button class="primary" :disabled="busy || !school">创建账号</button>
      </form>
      <form @submit.prevent="createCourse">
        <h3>建立课程与班级</h3>
        <label>课程名称<input v-model="name" required maxlength="100" /></label>
        <label>班级名称<input v-model="className" required maxlength="100" /></label>
        <label>授课教师<select v-model="teacher" required><option value="" disabled>选择本校教师</option><option v-for="t in teachers" :key="t.id" :value="t.id">{{ t.username }}</option></select></label>
        <button class="primary" :disabled="busy || !school">创建课程</button>
      </form>
    </template>
    <h3>授权课程</h3>
    <article v-for="c in courses" :key="c.id"><strong>{{ c.name }} · {{ c.class_name }}</strong><button :disabled="busy" @click="invite(c.id)">生成单人邀请</button><button :disabled="busy" @click="work(()=>showStatus(c.id))">查看邀请状态</button></article>
    <p v-if="!courses.length">暂无授权课程</p>
    <div v-if="statusCourse"><h3>邀请状态</h3><p v-if="!busy&&!error&&!statuses.length">暂无邀请</p><article v-for="s in statuses" :key="s.id"><p>{{s.status==='accepted'?'已接受':s.status==='expired'?'已过期':'待接受'}} · 到期 {{s.expires_at}}</p><p v-if="s.student_id">学生编号：{{s.student_id}}</p></article></div>
    <div v-if="invitation"><button @click="copyInvite">复制邀请</button><p>请将邀请交给对应学生，在“我的 → 学校与可选资料”中加入。每份邀请仅供一名学生使用，7 天内有效。</p><code style="overflow-wrap:anywhere">{{ invitation }}</code><p>到期时间：{{ expires }}</p></div>
  </section>
</template>
