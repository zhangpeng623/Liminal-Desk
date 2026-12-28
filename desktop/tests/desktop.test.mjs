import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm, writeFile, readFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { tmpdir } from 'node:os'
import { _electron as electron } from 'playwright-core'

const packaged = process.env.AMY_PACKAGED
async function launch(folder, run) {
  const opts = folder
    ? {args:['tests/local-cam.cjs','--user-data-dir='+folder], env:{...process.env, AMY_FIXTURE:folder}}
    : packaged ? {executablePath:resolve(packaged),args:['--demo']} : {args:['.','--demo']}
  const app = await electron.launch({...opts, timeout:15000})
  try {
    const page = await app.firstWindow({timeout:12000})
    page.setDefaultTimeout(8500)
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const input = page.getByLabel('输入消息')
    const button = name=>page.getByRole('button',{name, exact:true})
    const ask = async (text, reply) => {
      await input.fill(text)
      await input.press('Enter')
      await page.locator('.answer').last().getByText(reply).first().waitFor()
    }
    const screenshot = async name=>{
      if (!process.env.AMY_SCREENSHOTS) return
      await page.waitForTimeout(450)
      await page.screenshot({path:join(process.env.AMY_SCREENSHOTS,name+'.png'),scale:'css'})
    }
    await page.getByText('你好，我是艾米，你的办公助手',{exact:true}).waitFor()
    await page.getByText(/MiniCPM/).waitFor()
    await run({page,app,input,button,ask,screenshot})
    assert.deepEqual(errors,[])
  } finally { await app.close() }
}

test('演示窗口支持聊天、备忘录、总结和隐私遮挡',async()=>{
  await launch(null,async({page,app,input,button,ask,screenshot})=>{
    await page.locator('.mode-demo').waitFor()
    await screenshot('amy-home')
    await ask('帮我记一下，整理演示材料',/已记入/)
    await ask('查看备忘录',/项待办/)
    await page.locator('.answer').last().getByText('整理演示材料').waitFor()
    await page.locator('.amy-nav').getByText('备忘录').click()
    await button('标记完成 整理演示材料').click()
    await page.getByRole('button',{name:/已完成/}).click()
    await page.locator('.memo-list').getByText('整理演示材料').waitFor()
    await screenshot('amy-memos')
    await button('返回聊天').click()
    await ask('总结今天的工作',/今日工作总结/)
    await page.locator('.answer').last().getByText('整理演示材料').waitFor()
    await screenshot('amy-daily')
    await input.fill('未发出的草稿')
    await button('隐藏内容').click()
    await page.getByText('内容已隐藏').waitFor()
    assert.equal(await page.locator('.amy-sidebar').isVisible(),false)
    assert.equal(await input.isVisible(),false)
    await page.keyboard.press('Control+Shift+h')
    await input.waitFor()
    assert.equal(await input.inputValue(),'未发出的草稿')
    await button('新聊天').click()
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(780,540))
    await ask('设置明天8点闹钟',/不会响铃/)
    await screenshot('amy-small')
    await ask('能帮我设置明天早上八点的提醒吗',/08:00/)
    await page.locator('.answer').last().getByText('定时提醒').waitFor()
    await button('设置明天8点闹钟 的选项').click()
    await button('重命名').click()
    await page.getByLabel('会话名称').fill('早起提醒')
    await button('保存').click()
    await button('早起提醒 的选项').click()
    await button('删除').click()
    await button('确认删除').click()
    await button('早起提醒').waitFor({state:'detached'})
    await input.fill('演示现场的草稿')
    await button('模拟 CAM 语音').click()
    await button('新建会话').click()
    await page.getByText('已打开新的语音会话').waitFor()
    await button('模拟 CAM 语音').click()
    await button('设置明天 8 点闹钟').click()
    await page.locator('.question').getByText('设置明天8点闹钟').waitFor()
    await page.locator('.answer').getByText(/不会响铃/).waitFor()
    await button('后退').click()
    assert.equal(await input.inputValue(),'演示现场的草稿')
  })
})

test('CAM 新会话自动切换、草稿恢复、断网重启只读和重连',async()=>{
  const dir = await mkdtemp(join(tmpdir(),'amy-test-'))
  try {
    await launch(dir,async({page,input,button,ask})=>{
      await page.locator('.mode-online').waitFor()
      await input.fill('你好')
      await input.press('Enter')
      await page.getByLabel('API Key').fill('test-only-local-no-network')
      await button('验证并保存').click()
      await page.locator('.model').getByText('5-2B').waitFor()
      assert.equal(await input.inputValue(),'你好')
      assert.equal(await page.locator('.answer').count(),0)
      await ask('你好',/模型响应 你好/)
      await input.fill('旧会话的草稿')
      await writeFile(join(dir,'session'),'')
      await page.locator('.cam-source').waitFor()
      await page.locator('.question').getByText('设置明天8点闹钟').waitFor()
      assert.equal(await input.inputValue(),'')
      await button('你好').click()
      assert.equal(await input.inputValue(),'旧会话的草稿')
      await writeFile(join(dir,'offline'),'')
      await page.locator('.mode-offline').waitFor()
      await ask('今天天气怎么样',/模型响应 今天天气怎么样/)
      await ask('设置明天8点闹钟',/暂时无法修改/)
    })
    await launch(dir,async({page,button})=>{
      await page.locator('.mode-offline').waitFor()
      assert.equal(await page.locator('.amy-thread').count(),2)
      await page.locator('.amy-nav').getByText('备忘录').click()
      await page.locator('.memo-list').getByText('闹钟').waitFor()
      assert.equal(await page.getByLabel('备忘录内容').count(),0)
      await rm(join(dir,'offline'))
      await page.getByLabel('备忘录内容').waitFor()
      await button('返回聊天').click()
      await button('设置明天8点闹钟').click()
      assert.equal(await page.locator('.messages article').count(),2)
    })
  } finally {await rm(dir,{recursive:true,force:true,maxRetries:5})}
})

test('Windows 密钥加密、恢复及移除，全程不发送聊天',async()=>{
  const dir=await mkdtemp(join(tmpdir(),'amy-profile-'))
  const file=join(dir,'Liminal Desk','Amy','modelbest.bin')
  const fake='test-only-local-no-network'
  try {
    await launch(dir,async({page,button})=>{
      await page.locator('.mode-online').waitFor()
      await page.locator('.model').click()
      await page.getByLabel('API Key').fill('invalid-test-no-network')
      await button('验证并保存').click()
      await page.getByRole('alert').getByText(/401/).or(page.locator('[role=alert]').filter({hasText:'401'})).first().waitFor()
      await assert.rejects(readFile(file),{code:'ENOENT'})
      await page.getByLabel('API Key').fill(fake)
      await button('验证并保存').click()
      await page.locator('.model').getByText('5-2B').waitFor()
      assert.equal((await readFile(file)).includes(fake),false)
    })
    await launch(dir,async({page,button})=>{
      await page.locator('.model').getByText('5-2B').click()
      await button('移除密钥').click()
      await page.locator('.model').getByText('配置').waitFor()
      await assert.rejects(readFile(file),{code:'ENOENT'})
    })
  } finally {await rm(dir,{recursive:true,force:true,maxRetries:5})}
})
