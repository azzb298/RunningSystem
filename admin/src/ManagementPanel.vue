<script setup lang="ts">
import { onMounted, ref } from 'vue';
type Http = <T>(method: string, path: string, data?: unknown) => Promise<T>;
type Summary = { record_count:number; effective_count:number; invalid_count:number; credited_count:number; credited_students:number; distance_m:number; management_valid:number; management_invalid:number };
type Run = { id:string; started_at:string; state:string; student_id:string; validity:{status:string}; decision:{credited?:boolean}|null; management_mark:{value:string}|null };
type Student = { id:string; school_id:string; summary:Summary };
type Course = { id:string; name:string; class_name:string; school_id:string };
const props=defineProps<{api:Http; schools:Array<{id:string;name:string}>; plans:Array<{id:string;name:string}>}>();
const emit=defineEmits<{view:[run:Run]}>();
const busy=ref(false),error=ref(''),loaded=ref(false),summary=ref<Summary|null>(null);
const courses=ref<Course[]>([]),runs=ref<Run[]>([]),students=ref<Student[]>([]);
const filters=ref({school_id:'',course_id:'',class_name:'',task_id:'',starts_on:'',ends_on:'',validity:'',mark:'',student_id:''});
const nextRun=ref<number|null>(null),nextStudent=ref<number|null>(null),query=ref('');
async function work(fn:()=>Promise<void>) { busy.value=true;error.value='';try{await fn();}catch(e){error.value=e instanceof Error?e.message:'查询失败';}finally{busy.value=false;} }
function path(base:string,offset=0){return `${base}?${query.value}&limit=20&offset=${offset}`;}
async function records(offset=0){ const r=await props.api<{items:Run[];next_offset:number|null;summary:Summary}>('GET',path('/admin/runs',offset));runs.value=offset?[...runs.value,...r.items]:r.items;nextRun.value=r.next_offset;summary.value=r.summary; }
async function roster(offset=0){const r=await props.api<{items:Student[];next_offset:number|null}>('GET',path('/admin/students',offset));students.value=offset?[...students.value,...r.items]:r.items;nextStudent.value=r.next_offset;}
async function search(){loaded.value=false;summary.value=null;runs.value=[];students.value=[];nextRun.value=null;nextStudent.value=null;query.value=new URLSearchParams(Object.entries(filters.value).filter(([,v])=>v)).toString();await records();await roster();loaded.value=true;}
function selectStudent(id:string){filters.value.student_id=id;void work(search);}
async function initialize(){let offset:number|null=0;while(offset!==null){const r:{items:Course[];next_offset:number|null}=await props.api('GET',`/admin/courses?limit=100&offset=${offset}`);courses.value.push(...r.items);offset=r.next_offset;}await search();}
onMounted(()=>void work(initialize));
</script>
<template>
<section>
<h2>管理概况与学生记录</h2><p class="muted">仅显示当前账号授权范围。筛选后的系统结果与管理意见分别统计；学生使用系统编号，未接入真实身份核验。</p>
<p v-if="error" role="alert" class="error">查询失败：{{error}}。请重试；不能据此认为完成数为零。</p>
<form @submit.prevent="work(search)">
<label>学校<select v-model="filters.school_id" :disabled="busy"><option value="">全部授权学校</option><option v-for="s in schools" :key="s.id" :value="s.id">{{s.name}}</option></select></label>
<label>课程<select v-model="filters.course_id" :disabled="busy"><option value="">全部授权课程</option><option v-for="c in courses.filter(c=>!filters.school_id||c.school_id===filters.school_id)" :key="c.id" :value="c.id">{{c.name}} · {{c.class_name}}</option></select></label>
<label>班级<input v-model="filters.class_name" maxlength="100" :disabled="busy" placeholder="按班级名称筛选已授权关系"/></label>
<label>任务<select v-model="filters.task_id" :disabled="busy"><option value="">全部任务／自由记录</option><option v-for="p in plans" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
<label>开始日期（北京时间）<input type="date" v-model="filters.starts_on" :disabled="busy"/></label><label>结束日期（含当天）<input type="date" v-model="filters.ends_on" :disabled="busy"/></label>
<label>系统有效性<select v-model="filters.validity" :disabled="busy"><option value="">全部</option><option value="valid">有效</option><option value="invalid">异常</option><option value="unassessed">待评估</option></select></label>
<label>管理标记<select v-model="filters.mark" :disabled="busy"><option value="">全部</option><option value="none">未标记</option><option value="valid">标记有效</option><option value="invalid">标记无效</option></select></label>
<p v-if="filters.student_id">当前学生：{{filters.student_id}} <button type="button" :disabled="busy" @click="filters.student_id='';work(search)">返回全部学生</button></p>
<button class="primary" :disabled="busy">{{busy?'查询中…':'应用筛选'}}</button></form>
<template v-if="loaded&&!error">
<div v-if="summary"><h3>系统结果</h3><p>记录 {{summary.record_count}} · 有效运动 {{summary.effective_count}} · 异常 {{summary.invalid_count}}</p><p>学校计入 {{summary.credited_count}} 次 / {{summary.credited_students}} 人 · 有效距离 {{(summary.distance_m/1000).toFixed(2)}} km</p><h3>独立管理标记</h3><p>有效 {{summary.management_valid}} · 无效 {{summary.management_invalid}}（不参与上方结算）</p></div>
<h3>学生列表</h3><article v-for="s in students" :key="s.id"><code>{{s.id}}</code><p>有效运动 {{s.summary.effective_count}} · 学校计入 {{s.summary.credited_count}} 次</p><button :disabled="busy" @click="selectStudent(s.id)">查看该学生授权记录</button></article><p v-if="!students.length">此范围暂无学生。</p><button v-if="nextStudent!==null" :disabled="busy" @click="work(()=>roster(nextStudent!))">更多学生</button>
<h3>记录明细</h3><article v-for="r in runs" :key="r.id"><p>{{r.started_at}} · {{r.state}} · 系统{{r.validity.status==='valid'?'有效':r.validity.status==='invalid'?'异常':'待评估'}}</p><p>学校{{r.decision?.credited?'已计入':'未计入'}} · 管理{{r.management_mark?(r.management_mark.value==='valid'?'标记有效':'标记无效'):'未标记'}}</p><button @click="emit('view',r)">查看记录详情</button></article><p v-if="!runs.length">此范围暂无匹配记录。</p><button v-if="nextRun!==null" :disabled="busy" @click="work(()=>records(nextRun!))">更多记录</button>
</template>
</section>
</template>
