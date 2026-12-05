/* 弹窗统一行为：点遮罩关闭、Esc 关闭、尺寸自适应 */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('dialog').forEach(d => {
    d.addEventListener('click', e => {
      if (e.target !== d) return;              // 只处理遮罩/空白处
      const r = d.getBoundingClientRect();
      const inBox = e.clientX >= r.left && e.clientX <= r.right &&
                    e.clientY >= r.top && e.clientY <= r.bottom;
      if (inBox) return;                       // 点内容区不关
      d.close();
    });
  });
});
