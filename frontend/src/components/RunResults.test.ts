import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import RunResults from './RunResults.vue';
import type { Run } from '../composables/workspaceTypes';

const run = (result_json: Run['result_json']): Run => ({ id: 'run', project_id: 'project', submission_id: null, mode: 'manual', revision: 2, status: 'finished', created_at: '2026-10-10T00:00:00Z', result_json });
const global = { stubs: { ElTag: { template: '<span><slot /></span>' }, ElCollapse: { template: '<section><slot /></section>' }, ElCollapseItem: { template: '<article><slot /></article>' } } };

describe('execution evidence display', () => {
  it('renders student output as inert text', () => {
    const output = '<img src=x onerror="alert(document.cookie)"><script>steal()</script>';
    const wrapper = mount(RunResults, { props: { run: run({ stdout: output }), revision: 2, dirty: false, diagnostics: [] }, global });
    expect(wrapper.text()).toContain(output); expect(wrapper.find('img').exists()).toBe(false); expect(wrapper.find('script').exists()).toBe(false);
  });
  it('does not expose hidden case evidence to a student even if an unexpected payload contains it', () => {
    const wrapper = mount(RunResults, { props: { run: run({ cases: [{ name: 'hidden', hidden: true, verdict: 'wrong_answer', stdin: 'secret input', expected_output: 'secret expected', stdout: 'secret echoed', stderr: 'secret error' }] }), revision: 2, dirty: false, diagnostics: [], teacher: false }, global });
    expect(wrapper.text()).not.toContain('secret'); expect(wrapper.text()).toContain('隐藏测试仅展示');
  });
  it('disables compilation navigation when the student has edited beyond the run snapshot', () => {
    const wrapper = mount(RunResults, { props: { run: run({ compile_output: 'src/Main.java:2: error' }), revision: 2, dirty: true, diagnostics: [{ path: 'src/Main.java', line: 2, message: 'error' }] }, global });
    expect(wrapper.text()).toContain('对应旧版本'); expect(wrapper.find('button').attributes('disabled')).toBeDefined();
  });
});
