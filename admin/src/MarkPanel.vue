<script setup lang="ts">
import { ref, watch } from 'vue';
type Http=<T>(method:string,path:string,data?:unknown)=>Promise<T>;
type Mark={id:string;version:number;value:string;reason:string;author:string;created_at:string};
const props=defineProps<{api:Http;runId:string}>();
const busy=ref(false),error=ref(''),reason=ref(''),version=ref(0),current=ref<Mark|null>(null),items=ref<Mark[]>([]),next=ref<number|null>(null),ready=ref(false);
let attempt:{signature:string;body:unknown}|undefined;
async function work(fn:()=>Promise<void>){busy.value=true;error.value='';try{await fn();}catch(e){error.value=e instanceof Error?e.message:'标记失败';}finally{busy.value=false;}}
async function load(offset=0){const r=await props.api<{items:Mark[];current:Mark|null;version:number;next_offset:number|null}>('GET',`/admin/runs/${props.runId}/marks?limit=20&offset=${offset}`);items.value=offset?[...items.value,...r.items]:r.items;current.value=r.current;version.value=r.version;next.value=r.next_offset;ready.value=true;}
function save(value:string){void work(async()=>{const signature=JSON.stringify([props.runId,version.value,value,reason.value]);if(attempt?.signature!==signature)attempt={signature,body:{value,reason:reason.value,expected_version:version.value,request_key:crypto.randomUUID()}};await props.api('POST',`/admin/runs/${props.runId}/marks`,attempt.body);await load();attempt=undefined;reason.value='';});}
watch(()=>props.runId,()=>{ready.value=false;current.value=null;items.value=[];reason.value='';attempt=undefined;void work(()=>load());},{immediate:true});
</script>
<template><section><h3>独立管理标记</h3><p>仅作管理标记，不改变系统结算、个人计划或宠物奖励。全部历史保留。</p><p v-if="error" role="alert" class="error">{{error}}</p><p v-if="current">当前：{{current.value==='valid'?'标记有效':'标记无效'}} · {{current.author}} · {{current.created_at}} · v{{current.version}}</p><p v-else-if="ready">尚未标记</p><label>标记原因<textarea v-model="reason" maxlength="500" :disabled="busy"/></label><button :disabled="busy||!ready||!reason.trim()" @click="save('valid')">标记为有效</button><button :disabled="busy||!ready||!reason.trim()" @click="save('invalid')">标记为无效</button><button :disabled="busy" @click="work(()=>load())">刷新最新标记</button><article v-for="m in items" :key="m.id"><p>v{{m.version}} · {{m.value==='valid'?'有效':'无效'}} · {{m.author}} · {{m.created_at}}</p><p>{{m.reason}}</p></article><button v-if="next!==null" :disabled="busy" @click="work(()=>load(next!))">更多标记历史</button></section></template>
