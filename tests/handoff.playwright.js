#!/usr/bin/env node
'use strict';
// Run with the optional Playwright installation used by scripts/camera_pair.cjs.
// Route every request locally, including two synthetic forwarded camera feeds.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

async function main() {
  const browser = await chromium.launch({executablePath:process.env.GEM_CHROMIUM_PATH || undefined});
  try {
    const page = await browser.newPage({viewport:{width:960,height:900}});
    page.setDefaultTimeout(3000);
    const origin = 'http://127.0.0.1:18088';
    const previews = [], issues = [];
    let camera = 'ok', jpeg;
    page.on('pageerror', e=>issues.push(e.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin === origin && url.pathname === '/') {
        return route.fulfill({contentType:'text/html', headers:{
          'Content-Security-Policy':"default-src 'self'; img-src 'self' http://127.0.0.1:*; object-src 'none'",
        }, body:'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/style.css">'+
          '<main><div id="gemHandoff"></div></main><script src="/cameras.js"></script><script src="/gem-handoff.js"></script>'});
      }
      if (url.origin === origin && ['/style.css','/cameras.js','/gem-handoff.js','/paper-tile.webp','/Archivo.woff2','/IBMPlexMono-Regular.woff2'].includes(url.pathname)) {
        return route.fulfill({path:path.join(__dirname,'../www',url.pathname.slice(1))});
      }
      if (['http://127.0.0.1:18082/stream.mjpg','http://127.0.0.1:18083/stream.mjpg'].includes(url.href)) {
        previews.push(url.href);
        return route.fulfill({contentType:'image/jpeg', headers:{'Cache-Control':'no-store',
          'Access-Control-Allow-Origin':camera==='denied'?'https://invalid.example':origin},
          body:Buffer.from(jpeg[camera==='small'?1:0],'base64')});
      }
      issues.push('Unexpected request '+url.href);
      return route.abort();
    });
    await page.goto(origin);
    jpeg = await page.evaluate(() => {
      window.sent = [];
      window.gemShadowPredict = async payload => {
        window.sent.push(payload);
        return {target:payload.positions,stage:'check'};
      };
      return [640,320].map(w=>{
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = w*3/4;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#123456';
        ctx.fillRect(0,0,canvas.width,canvas.height);
        return canvas.toDataURL('image/jpeg').split(',')[1];
      });
    });
    const ui = name => page.locator('#gh-'+name);
    const status = text => page.waitForFunction(s=>document.querySelector('#gh-status').textContent.includes(s),text);
    await ui('setup').locator('> summary').click();
    assert.equal(previews.length,0);
    await ui('sample').fill('[1,2,3,4,5,6,7]');
    await ui('preview').click();
    await status('eight');
    await ui('head').fill('https://example.com/stream.mjpg');
    await ui('preview').click();
    await status('loopback');
    assert.equal(previews.length,0);
    await ui('head').fill('http://127.0.0.1:18083/stream.mjpg');
    await ui('map').locator('> summary').click();
    await ui('sign3').selectOption('-1');
    await ui('offset3').fill('3');
    await ui('zero').fill('100');
    await ui('full').fill('0');
    // Name order is deliberately different from the inference order.
    await ui('sample').fill(JSON.stringify({'gripper.pos':80,'joint_2.pos':2,'joint_3.pos':3,
      'joint_4.pos':15,'joint_5.pos':5,'joint_6.pos':6,'joint_7.pos':7,'joint_1.pos':1}));
    const download = page.waitForEvent('download');
    await ui('save').click();
    const profile = JSON.parse(fs.readFileSync(await (await download).path(),'utf8'));
    assert.deepEqual(Object.keys(profile).sort(),['cameras','gripper','offsets_deg','order','signs','version']);
    assert.equal(profile.order[7], 'gripper.pos');
    assert.equal(profile.signs[3], -1);
    assert.equal(profile.cameras.head.width,640);
    const upload = value => ui('file').setInputFiles({name:'profile.json',mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify(value))});
    await ui('offset3').fill('90');
    await upload({...profile,order:[...profile.order].reverse()});
    await status('eight axes');
    assert.equal(await ui('offset3').inputValue(),'90');
    await upload(profile);
    await status('Profile loaded');
    assert.equal(await ui('offset3').inputValue(),'3');
    assert.equal(previews.length,0);
    camera = 'small';
    await ui('preview').click();
    await status('640 × 480');
    assert.equal(await ui('review').isVisible(),false);
    camera = 'denied';
    await ui('preview').click();
    await status('CORS');
    assert.equal(await ui('review').isVisible(),false);
    camera = 'ok';
    await ui('preview').click();
    await status('Local preview only');
    assert.equal(await ui('predict').isDisabled(),true);
    await ui('confirm').check();
    await ui('sample').fill('1 2 3 15 5 6 7 80');
    assert.equal(await ui('review').isVisible(),false);
    assert.equal(await ui('predict').isDisabled(),true);
    await ui('preview').click();
    await status('Local preview only');
    await ui('confirm').check();
    assert.equal(await page.evaluate(()=>window.sent.length),0);
    await ui('predict').click();
    await status('One prediction received');
    const sent = await page.evaluate(()=>window.sent);
    assert.equal(sent.length,1);
    assert.equal(sent[0].model,'act');
    assert.deepEqual(Object.keys(sent[0]).sort(),['head','model','positions','wrist']);
    assert.deepEqual(sent[0].positions,[1,2,3,-12,5,6,7,20]);
    for (const name of ['head','wrist']) assert.ok(sent[0][name].startsWith('/9j/'));
    assert.equal(await ui('predict').isDisabled(),true);
    await ui('preview').click();
    await status('Local preview only');
    await ui('confirm').check();
    await ui('model').selectOption('xvla');
    assert.equal(await ui('review').isVisible(),false);
    assert.equal(await ui('predict').isDisabled(),true);
    await ui('preview').click();
    await status('Local preview only');
    assert.equal(await page.evaluate(()=>window.sent.length),1);
    await ui('confirm').check();
    await ui('predict').click();
    await status('One prediction received');
    const after = await page.evaluate(()=>window.sent);
    assert.deepEqual(after,[sent[0],{...sent[0],model:'xvla'}]);
    assert.match(await ui('result').textContent(),/X-VLA prediction/);
    await page.setViewportSize({width:360,height:890});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth));
    await ui('clear').click();
    assert.equal(await ui('sample').inputValue(),'');
    assert.equal(await ui('result').isVisible(),false);
    await Promise.all([page.waitForURL(url=>url.searchParams.has('wrist')),ui('apply').click()]);
    assert.equal(new URL(page.url()).searchParams.get('head'),profile.cameras.head.url);
    await page.waitForLoadState('load');
    assert.equal(await ui('sample').inputValue(),'');
    assert.equal(await ui('offset3').inputValue(),'3');
    await Promise.all([page.waitForURL(url=>url.search==='?scene=virtual'),ui('virtual').click()]);
    await page.waitForLoadState('load');
    await ui('setup').locator('> summary').click();
    await Promise.all([page.waitForURL(url=>!url.search),ui('auto').click()]);
    assert.deepEqual(issues,[]);
    console.log('GEM camera mapping, read-only preview and one-shot ACT and X-VLA consent passed.');
  } finally { await browser.close(); }
}
main().catch(error=>{ console.error(error); process.exitCode=1; });
