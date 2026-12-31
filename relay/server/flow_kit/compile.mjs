import {compile} from '@tailwindcss/node';
import {Scanner} from '@tailwindcss/oxide';
import {readFileSync,writeFileSync} from 'node:fs';
const base=process.cwd();
const compiler=await compile(readFileSync(process.argv[2],'utf8'),{base,onDependency:()=>{}})
const tokens=new Scanner({sources:[{base,pattern:'**/*.{ts,tsx}',negated:false}]}).scan();
const css=compiler.build(tokens);
writeFileSync(process.argv[2],css);
console.log(css.length,'bytes compiled from',tokens.length,'tokens');
