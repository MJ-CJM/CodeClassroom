<script setup lang="ts">
import { computed } from 'vue';
import type { Diagnostic, Run } from '../composables/workspaceTypes';
const props = defineProps<{ run: Run | null; revision: number; dirty: boolean; diagnostics: Diagnostic[]; teacher?: boolean }>();
const emit = defineEmits<{ locate: [diagnostic: Diagnostic] }>();
const statusLabels: Record<string, string> = { queued: '排队中', dispatching: '正在派发', running: '执行中', finished: '已完成', platform_error: '执行服务异常' };
const verdictLabels: Record<string, string> = { accepted: '通过', success: '运行成功', passed: '通过', failed: '未通过', wrong_answer: '答案不匹配', compile_error: '编译失败', compilation_error: '编译失败', runtime_error: '运行失败', time_limit: '运行超时', time_limit_exceeded: '运行超时', resource_limit: '资源超限', memory_limit_exceeded: '内存超限', output_limit_exceeded: '输出超限', platform_error: '执行服务异常' };
const result = computed(() => props.run?.result_json);
const stale = computed(() => !!props.run && (props.run.revision !== props.revision || props.dirty));
function verdict(value?: string) { return value ? verdictLabels[value] ?? value : '等待结果'; }
</script>
<template>
  <section class="run-results" aria-label="运行结果">
    <div v-if="!run" class="no-run">运行结果会显示在这里。自动测试仅提供批改依据，最终成绩由教师确认。</div>
    <template v-else>
      <div class="result-head"><el-tag :type="run.status === 'platform_error' ? 'danger' : 'info'">{{ statusLabels[run.status] ?? run.status }}</el-tag><strong v-if="result?.verdict">{{ verdict(result.verdict) }}</strong><span>修订 {{ run.revision }}</span><span v-if="result?.total !== undefined">测试 {{ result.passed ?? 0 }} / {{ result.total }}</span><el-tag v-if="stale" type="warning" size="small">对应旧版本</el-tag></div>
      <p v-if="result?.message" class="result-message">{{ result.message }}</p>
      <div v-if="diagnostics.length" class="diagnostics"><button v-for="(d, index) in diagnostics" :key="index" @click="emit('locate', d)" :disabled="stale">{{ d.path }}:{{ d.line }} — {{ d.message }}</button><small v-if="stale">代码已改变，请打开对应提交快照或重新运行后定位。</small></div>
      <div v-if="result?.compile_output" class="output-block"><strong>编译信息</strong><pre>{{ result.compile_output }}</pre></div>
      <div v-if="result?.stdout !== undefined" class="output-block"><strong>标准输出</strong><pre>{{ result.stdout || '（无输出）' }}</pre></div>
      <div v-if="result?.stderr" class="output-block"><strong>标准错误</strong><pre>{{ result.stderr }}</pre></div>
      <el-collapse v-if="result?.cases?.length">
        <el-collapse-item v-for="(test, index) in result.cases" :key="index" :title="`${test.hidden ? '隐藏测试' : (test.name || '公开测试')} ${index + 1} · ${verdict(test.verdict)}`">
          <p v-if="test.hidden && !teacher">隐藏测试仅展示通过／失败状态。</p>
          <template v-else>
            <div v-if="test.stdin !== undefined" class="output-block"><strong>输入</strong><pre>{{ test.stdin || '（空）' }}</pre></div>
            <div v-if="test.expected_output !== undefined" class="output-block"><strong>期望输出</strong><pre>{{ test.expected_output || '（空）' }}</pre></div>
            <div v-if="test.stdout !== undefined" class="output-block"><strong>实际输出</strong><pre>{{ test.stdout || '（空）' }}</pre></div>
            <pre v-if="test.stderr">{{ test.stderr }}</pre><pre v-if="test.compile_output">{{ test.compile_output }}</pre>
          </template>
        </el-collapse-item>
      </el-collapse>
    </template>
  </section>
</template>
<style scoped>
.run-results{padding:16px;min-height:130px;max-height:330px;overflow:auto;background:#fcfcfc}.no-run{color:#8f8f8f;font-size:13px;padding:20px 0}.result-head{display:flex;gap:14px;align-items:center;flex-wrap:wrap;font-size:12px;color:#727272}.result-head strong{color:#3f3f3f}.result-message{white-space:pre-wrap;font-size:13px}.output-block{margin:14px 0}.output-block strong{font-size:12px;color:#727272}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.7 "SFMono-Regular",Consolas,monospace;background:#f4f4f4;padding:10px;border-radius:5px;margin:5px 0;max-height:220px;overflow:auto}.diagnostics{display:flex;flex-direction:column;gap:6px;margin-top:12px}.diagnostics button{background:none;border:0;text-align:left;color:#b42318;font:12px/1.5 monospace;cursor:pointer}.diagnostics button:disabled{color:#a1a1a1;cursor:default}.diagnostics small{color:#a1a1a1}
</style>
