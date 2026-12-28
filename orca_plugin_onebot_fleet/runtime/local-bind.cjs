'use strict'
const net=require('node:net')
const listen=net.Server.prototype.listen
net.Server.prototype.listen=function(...args){
  const first=args[0]
  if(typeof first==='object' && first && 'port' in first) args[0]={...first,host:'127.0.0.1'}
  else if(typeof first==='number'||(typeof first==='string' && /^[0-9]+$/.test(first))){
    if(typeof args[1]==='string') args[1]='127.0.0.1'
    else args.splice(1,0,'127.0.0.1')
  } else if(first && typeof first==='object' && 'fd' in first) throw Error('Unexpected inherited listener')
  return listen.apply(this,args)
}
