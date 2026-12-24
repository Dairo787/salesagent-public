(function(){
  var d=document,h=d.documentElement;h.classList.remove('no-js');
  if(!('IntersectionObserver' in window))return;
  h.classList.add('js');
  var io=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){e.target.classList.add('is-in');io.unobserve(e.target)}})},{rootMargin:'0px 0px -6% 0px',threshold:.05});
  d.querySelectorAll('[data-reveal]').forEach(function(el){io.observe(el)});
  var f=d.querySelector('.book');if(f)(function(){
    var date=f.elements.date,time=f.elements.time,btn=f.querySelector('button'),msg=f.querySelector('.book__msg');
    var hours=JSON.parse(f.dataset.hours||'{}'),keys=['sun','mon','tue','wed','thu','fri','sat'],now=new Date();
    date.min=new Date(now.getTime()-now.getTimezoneOffset()*6e4).toISOString().slice(0,10);
    function opt(text){var o=d.createElement('option');o.textContent=text;time.appendChild(o)}
    function clock(m){return ('0'+Math.floor(m/60)).slice(-2)+':'+('0'+m%60).slice(-2)}
    function mins(t){var p=t.split(':');return p[0]*60+ +p[1]}
    function say(text){msg.textContent=text;msg.hidden=false}
    /* with known opening hours, offer real half-hour slots for the chosen weekday */
    if(Object.keys(hours).length)date.addEventListener('change',function(){
      var p=date.value.split('-');if(p.length<3)return;
      var h=hours[keys[new Date(+p[0],p[1]-1,+p[2]).getDay()]];
      time.textContent='';time.disabled=btn.disabled=!h;
      if(!h){opt(f.dataset.closed);return}
      for(var m=mins(h[0]);m+30<=mins(h[1]);m+=30)opt(clock(m));
    });
    f.addEventListener('submit',function(e){
      e.preventDefault();
      if(f.hasAttribute('data-preview')){say(f.dataset.previewSent);return}
      btn.disabled=true;
      fetch(f.getAttribute('action'),{method:'POST',body:new FormData(f)}).then(function(r){
        if(!r.ok)throw 0;say(f.dataset.sent);f.reset();btn.disabled=false;
      }).catch(function(){say(f.dataset.error);btn.disabled=false});
    });
  })();
  var dock=d.querySelector('.dock');if(!dock)return;
  var hero=d.querySelector('.hero'),cta=d.querySelector('.cta'),s={h:!!hero,c:false};
  var o=new IntersectionObserver(function(es){es.forEach(function(e){if(e.target===hero)s.h=e.isIntersecting;else s.c=e.isIntersecting});dock.classList.toggle('is-on',!s.h&&!s.c)});
  if(hero)o.observe(hero);else dock.classList.add('is-on');
  if(cta)o.observe(cta);
})();
