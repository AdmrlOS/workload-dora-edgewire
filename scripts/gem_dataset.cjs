#!/usr/bin/env node
'use strict';
// Offline only. Render two simultaneous views of each pre-action observation
// without connecting to a running simulator or requesting any control lease.
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {chromium} = require('playwright');
const www = path.join(__dirname, '..', 'www');

async function main() {
  const {values} = parseArgs({options: {
    survey: {type:'boolean', default:false},
    out: {type: 'string', default: 'build/gemdata'},
    trials: {type: 'string', default: '9'},
  }});
  const directory = path.resolve(values.out);
  const manifest = path.join(directory, 'manifest.jsonl');
  const dataset = JSON.parse(execFileSync(process.env.PYTHON || 'python3',
    ['-B', path.join(__dirname, 'gem_dataset.py'), values.trials, ...(values.survey ? ['--survey'] : [])], {maxBuffer: 32*1024*1024}));
  fs.mkdirSync(directory, {recursive: true});
  const browser = await chromium.launch({
    executablePath: process.env.GEM_CHROMIUM_PATH || undefined,
    args: process.env.GEM_SWIFTSHADER === '1' ? ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : [],
  });
  try {
    const page = await browser.newPage({offline: true});
    await page.setContent('<canvas id="wrist"></canvas><canvas id="head"></canvas>');
    await page.addScriptTag({path: path.join(www, 'arm-gl.js')});
    await page.evaluate(({mesh, geometry, survey}) => {
      const [width,height]=survey?[640,480]:[320,180];
      const model = ArmView.parseModel(Uint8Array.from(atob(mesh), c=>c.charCodeAt(0)).buffer);
      const views = {
        wrist: new ArmView(document.getElementById('wrist'), {pov:true}),
        head: new ArmView(document.getElementById('head'), {head:true}),
      };
      for (const [name, view] of Object.entries(views)) {
        Object.assign(geometry.cameras[name], {width,height});
        view.installModel(model);
      }
      window.renderPair = ({positions, scene, ball}) => {
        const pair = {};
        for (const [name, view] of Object.entries(views)) {
          view.lastScene = null;
          view.setState(positions, geometry, ball, scene);
          if (view.gl.isContextLost() || view.gl.getError() || view.canvas.width!==width || view.canvas.height!==height)
            throw Error('Failed to render '+name);
          pair[name] = view.canvas.toDataURL('image/jpeg', survey ? .92 : .85).split(',')[1];
        }
        return pair;
      };
    }, {mesh:fs.readFileSync(path.join(www, 'gem.bin'), 'base64'), geometry:dataset.geometry,survey:values.survey});
    const lines = [];
    for (const row of dataset.rows) {
      const pair = await page.evaluate(data=>window.renderPair(data), row);
      for (const name of ['wrist','head']) {
        row[name] = [row.trial, row.stage_index, row.stage, name].join('-')+'.jpg';
        fs.writeFileSync(path.join(directory, row[name]), Buffer.from(pair[name], 'base64'));
      }
      lines.push(JSON.stringify(row));
    }
    fs.writeFileSync(manifest+'.tmp', lines.join('\n')+'\n');
    fs.renameSync(manifest+'.tmp', manifest);
    console.log(lines.length+' paired observations written to '+manifest);
  } finally {
    await browser.close();
  }
}

main().catch(error=>{console.error(error.message);process.exitCode=1;});
