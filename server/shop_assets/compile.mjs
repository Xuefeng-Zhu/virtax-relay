import {compile} from '@tailwindcss/node';
import {Scanner} from '@tailwindcss/oxide';
import {readFileSync,writeFileSync} from 'node:fs';
const base=process.cwd();
const compiler=await compile(readFileSync('original.css','utf8'),{base,onDependency:()=>{}})
const tokens=new Scanner({sources:[{base,pattern:'src/**/*.{ts,tsx}',negated:false}]}).scan();
const css=compiler.build(tokens);
if(!css.includes('.min-h-full')||!css.includes('.text-accent'))throw Error('missing CSS')
writeFileSync('src/app/globals.css',css);
console.log(css.length,'bytes compiled from',tokens.length,'tokens');
