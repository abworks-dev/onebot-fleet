import type {} from 'orca/frame'
import {mountFleet} from './view.ts'

mountFleet(async input=>orca.plugin.request('personal.control',input,{timeoutMs:26000}),'Bot')
